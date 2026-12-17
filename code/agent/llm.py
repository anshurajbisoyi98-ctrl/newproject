"""Model client: schema-bound JSON, a disk cache, request pacing, a ledger and batching.

Free tiers limit requests per day, so `Collector` queues the calls a whole pass needs and sends
several independent cases in one request. Each answer is cached per case, not per batch.
"""
import base64
import hashlib
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import certifi

ROOT = Path(__file__).resolve().parents[2]
TLS = ssl.create_default_context(cafile=certifi.where())

# USD per 1M tokens (input, cached input, output), from provider pages read on 2026-12-12.
PRICES = {
    "openai/gpt-oss-120b": (0.33, 0.165, 0.71),
    "openai/gpt-oss-20b": (0.17, 0.085, 0.36),
    "qwen/qwen3.8-27b": (0.80, 0.80, 4.00),
    "gemini-3.8-flash": (0.75, 0.75, 3.75),
    "gemini-3.5-flash-lite": (0.30, 0.30, 2.50),
}
STRONG = [("gemini", m) for m in ("gemini-3.6-flash", "gemini-3.5-flash", "gemini-3-flash-preview",
                                  "gemini-3.8-flash", "gemini-3.7-flash")]
LITE = [("gemini", m) for m in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")]
GROQ = [("groq", "openai/gpt-oss-120b")]
ROLES = {
    "text": STRONG + [("gemini", "gemini-2.5-flash")] + LITE + GROQ,
    "write": [("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b")] + STRONG + LITE,
    "review": [("nvidia", "nvidia/nemotron-3-ultra-550b-a55b")],  # no backup: a weaker reviewer did harm
    "vision": LITE + STRONG[:1] + [("groq", "qwen/qwen3.8-27b")],
    "look": STRONG + [("gemini", "gemini-2.5-flash")] + LITE,
    "second_look": [("groq", "qwen/qwen3.8-27b"), ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b")] + STRONG + LITE,  # another provider, so errors differ
    "judge": GROQ + [("groq", "openai/gpt-oss-20b")],
}
BEDROCK = {"text": [("bedrock", "us.anthropic.claude-sonnet-5-5"), ("bedrock", "openai.gpt-oss-120b-1:0")],
           "write": [("bedrock", "us.anthropic.claude-sonnet-5-5")],
           "review": [("bedrock", "openai.gpt-oss-120b-1:0")],
           "vision": [("bedrock", "us.anthropic.claude-haiku-5-5"), ("bedrock", "qwen.qwen3-vl-235b-a22b")],
           "look": [("bedrock", "us.anthropic.claude-sonnet-5-5")],
           "second_look": [("bedrock", "qwen.qwen3-vl-235b-a22b")],
           "judge": [("bedrock", "openai.gpt-oss-120b-1:0")]}
BATCH = {"interpret": 14, "interpret_repair": 8, "requirements": 12, "write": 2, "write_repair": 1}
BATCH_NOTE = """

You will receive several independent items, each with an `item` number and its own `input`. Apply the
instructions above to each item on its own. Never carry a fact, number or ID from one item to another.
Return one entry in `results` for every item, with the same `item` number and your full `answer`."""


# Requests per minute we allow ourselves. Override with MODEL_RPM, e.g. "gemini=60,groq=30".
DEFAULT_RPM = {"groq": 28, "gemini": 5, "mistral": 20, "nvidia": 30, "bedrock": 60}
LITE_RPM = 10


class ModelError(Exception):
    pass


class BudgetExceeded(Exception):
    pass


class Pending(Exception):
    """The answer is not cached yet and has been queued for the next batch."""


def load_env(path=ROOT / ".env"):
    found = []
    if path.exists():
        for line in path.read_text().splitlines():
            name, sep, value = line.partition("=")
            if sep and not name.lstrip().startswith("#") and value.strip():
                found.append((name.strip(), value.strip().strip("\"'")))
    for name, value in found:
        os.environ[name] = value
    if os.environ.get("NIVIDIA_API_KEY"):  # common misspelling in .env
        os.environ.setdefault("NVIDIA_API_KEY", os.environ["NIVIDIA_API_KEY"])
    for base in ("GROQ_API_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY", "NVIDIA_API_KEY"):
        # One key per provider: a labelled name such as GROQ_API_KEY-1 counts if the plain one is unset.
        if not os.environ.get(base):
            os.environ[base] = next((v for n, v in [*found, *sorted(os.environ.items())] if n.startswith(base) and v), "")


class Client:
    def __init__(self, cache_dir=ROOT / ".cache/llm", cap_usd=15.0, offline=False):
        load_env()
        self.cache, self.cap, self.offline = Path(cache_dir), cap_usd, offline
        self.cache.mkdir(parents=True, exist_ok=True)
        self.spent, self.calls, self._lock = 0.0, [], threading.Lock()
        self.salt = ""  # set by tools that compare models, so each model gets its own cached answer
        self._aws = None
        self._blocked = {}  # model -> time before which it should not be called
        self._next = {}  # model -> earliest start of the next request
        self.rpm = dict(DEFAULT_RPM)
        order = os.environ.get("MODEL_ORDER", "")  # "groq" for a paid Groq key, "bedrock" for AWS
        self.roles = {k: ({"groq": GROQ if k == "text" else [], "bedrock": BEDROCK[k]}.get(order, [])
                          + v) for k, v in ROLES.items()}
        for pair in filter(None, os.environ.get("MODEL_RPM", "").split(",")):
            name, _, value = pair.partition("=")
            self.rpm[name.strip()] = float(value)

    def _pace(self, provider, model):
        """Reserve the next request slot for this model and wait for it."""
        with self._lock:
            start = max(time.time(), self._next.get(model, 0), self._blocked.get(model, 0))
            rpm = self.rpm[provider]
            if "lite" in model:
                rpm = max(rpm, LITE_RPM)
            self._next[model] = start + 60 / rpm
        time.sleep(max(0, start - time.time()))

    def available(self, provider):
        if provider == "bedrock":
            return os.environ.get("MODEL_ORDER") == "bedrock"
        return bool(os.environ.get({"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY",
                                    "mistral": "MISTRAL_API_KEY",
                                    "nvidia": "NVIDIA_API_KEY"}[provider]))

    @staticmethod
    def digest(system, user, schema, images):
        return hashlib.sha256(json.dumps(
            [system, user, schema, [hashlib.sha256(p.read_bytes()).hexdigest() for p in images]],
            sort_keys=True).encode()).hexdigest()[:40]

    def cached(self, key):
        path = self.cache / f"{key}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def store(self, key, data, call):
        (self.cache / f"{key}.json").write_text(
            json.dumps({"data": data, "call": call}, ensure_ascii=False), encoding="utf-8")

    def json(self, role, system, user, schema, images=(), case_id=None, stage="", max_tokens=2500):
        """Return (data, call record) for one case, from the cache when possible."""
        images = [Path(p) for p in images]
        key = self.digest(system + self.salt, user, schema, images)
        saved = self.cached(key)
        if saved:
            return saved["data"], self._record(saved["call"], case_id, stage, cached=True)
        data, call = self.generate(role, system, user, schema, images, max_tokens)
        self.store(key, data, call)
        return data, self._record(call, case_id, stage, cached=False)

    def generate(self, role, system, user, schema, images=(), max_tokens=2500):
        """Try each model for the role in order and return the first usable answer."""
        errors = []
        if self.offline:
            raise ModelError("no cached response and the client is offline")
        for provider, model in self.roles[role]:
            if not self.available(provider):
                continue
            if self._blocked.get(model, 0) > time.time() + 300:
                errors.append(f"{model}: daily limit")
                continue
            with self._lock:
                if self.spent >= self.cap:
                    raise BudgetExceeded(f"spending cap of ${self.cap:.2f} reached")
            try:
                data, usage = self._call(provider, model, system, user, schema, images, max_tokens)
            except ModelError as e:
                errors.append(f"{model}: {e}"[:200])
                continue
            return data, {"provider": provider, "model": model, **usage, "fallback_after": errors}
        raise ModelError("; ".join(errors) or "no provider key is set")

    def _record(self, call, case_id, stage, cached):
        fresh, hit, out = PRICES.get(call["model"], (0, 0, 0))
        cost = ((call["input_tokens"] - call["cached_tokens"]) * fresh
                + call["cached_tokens"] * hit + call["output_tokens"] * out) / 1e6
        record = {**call, "cost_usd": round(cost, 6), "case_id": case_id, "stage": stage,
                  "from_disk_cache": cached}
        with self._lock:
            self.calls.append(record)
            if not cached:
                self.spent += cost
        return record

    def _call(self, provider, model, system, user, schema, images, max_tokens):
        if provider == "bedrock":
            return self._bedrock(model, system, user, schema, images, max_tokens)
        build = {"groq": self._groq, "mistral": self._mistral, "nvidia": self._nvidia, "gemini": self._gemini}[provider]
        url, headers, body, parse = build(model, system, user, schema, images, max_tokens)
        last = "no attempt"
        for attempt in range(5):
            if self._blocked.get(model, 0) > time.time() + 300:
                raise ModelError("daily limit reached")
            self._pace(provider, model)
            try:
                req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
                    "Content-Type": "application/json", "User-Agent": "campaign-agent/1.0", **headers})
                with urllib.request.urlopen(req, timeout=300, context=TLS) as resp:
                    data, usage = parse(json.load(resp))
                if not isinstance(data, dict):  # an empty or bare "null" reply
                    raise TypeError("not an object")
                return data, usage
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")[:3000]
                last = f"HTTP {e.code} {text[:200]}"
                if e.code == 429:
                    delay = float(e.headers.get("retry-after") or 0) or _delay(text) or 5 * 2 ** attempt
                    if "PerDay" in text or "per day" in text.lower():
                        delay = max(delay, 3600)
                    self._blocked[model] = time.time() + delay + 0.5
                elif e.code in (500, 502, 503, 504, 529):
                    time.sleep(2 ** attempt)
                elif e.code == 400 and "json" in text.lower() and attempt < 2:
                    continue  # schema generation failure; the provider advises a retry
                else:
                    break
                if attempt == 2 and e.code in (500, 502, 503, 504, 529):
                    break  # overloaded: let the next model try
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = type(e).__name__
                time.sleep(2 ** attempt)
            except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
                last = f"unusable response ({type(e).__name__})"
        raise ModelError(last)

    def _bedrock(self, model, system, user, schema, images, max_tokens):
        """Amazon Bedrock through the normal AWS credential chain. The answer arrives as a tool call."""
        import boto3
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError
        with self._lock:
            if self._aws is None:
                self._aws = boto3.client(
                    "bedrock-runtime", region_name=os.environ.get("BEDROCK_REGION", "us-east-1"),
                    config=Config(read_timeout=300, retries={"max_attempts": 6, "mode": "adaptive"}))
        content = [{"image": {"format": "jpeg", "source": {"bytes": p.read_bytes()}}} for p in images]
        self._pace("bedrock", model)
        try:
            resp = self._aws.converse(
                modelId=model, system=[{"text": system}],
                messages=[{"role": "user", "content": content + [{"text": user}]}],
                inferenceConfig={"maxTokens": max_tokens + 2000},
                toolConfig={"tools": [{"toolSpec": {
                    "name": "answer", "description": "Return the full answer.",
                    "inputSchema": {"json": schema}}}]})
        except (ClientError, BotoCoreError) as e:
            raise ModelError(str(e)[:300]) from e
        use = resp["usage"]
        for block in resp["output"]["message"]["content"]:
            if "toolUse" in block:
                return block["toolUse"]["input"], {
                    "input_tokens": use["inputTokens"], "output_tokens": use["outputTokens"],
                    "cached_tokens": use.get("cacheReadInputTokens", 0)}
        raise ModelError("no structured answer returned")

    def _groq(self, model, system, user, schema, images, max_tokens):
        content = user if not images else [{"type": "text", "text": user}] + [
            {"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()}}
            for p in images]
        body = {"model": model, "temperature": 0, "seed": 7, "max_completion_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": "answer", "strict": True, "schema": schema}}}
        if "gpt-oss" in model:
            body["reasoning_effort"] = "low"

        def parse(r):
            use = r["usage"]
            return json.loads(r["choices"][0]["message"]["content"]), {
                "input_tokens": use["prompt_tokens"], "output_tokens": use["completion_tokens"],
                "cached_tokens": (use.get("prompt_tokens_details") or {}).get("cached_tokens") or 0}
        return ("https://api.groq.com/openai/v1/chat/completions",
                {"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"}, body, parse)

    def _mistral(self, model, system, user, schema, images, max_tokens):
        """Mistral's chat API has the same shape as Groq's, apart from a few field names."""
        _, _, body, parse = self._groq(model, system, user, schema, images, max_tokens)
        body["max_tokens"], body["random_seed"] = body.pop("max_completion_tokens"), body.pop("seed")
        return ("https://api.mistral.ai/v1/chat/completions",
                {"Authorization": f"Bearer {os.environ['MISTRAL_API_KEY']}"}, body, parse)

    def _nvidia(self, model, system, user, schema, images, max_tokens):
        _, _, body, parse = self._groq(model, system, user, schema, images, max_tokens)
        body["max_tokens"] = body.pop("max_completion_tokens") + 9000  # room for reasoning
        return ("https://integrate.api.nvidia.com/v1/chat/completions",
                {"Authorization": f"Bearer {os.environ['NVIDIA_API_KEY']}"}, body, parse)

    def _gemini(self, model, system, user, schema, images, max_tokens):
        parts = [{"text": user}] + [{"inlineData": {
            "mimeType": "image/jpeg", "data": base64.b64encode(p.read_bytes()).decode()}} for p in images]
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"parts": parts}],
                "generationConfig": {"temperature": 0, "seed": 7, "maxOutputTokens": max_tokens + 3000,
                                     "responseMimeType": "application/json",
                                     "responseJsonSchema": schema,
                                     **({} if "lite" in model or "2.5" in model else {"thinkingConfig": {"thinkingLevel": "low"}})}}

        def parse(r):
            use = r["usageMetadata"]
            text = "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"]
                           if not p.get("thought"))
            return json.loads(text), {
                "input_tokens": use["promptTokenCount"],
                "output_tokens": use.get("candidatesTokenCount", 0) + use.get("thoughtsTokenCount", 0),
                "cached_tokens": use.get("cachedContentTokenCount", 0)}
        return (f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                {"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, body, parse)


def _delay(text):
    m = re.search(r"(?:try again in|retry in)\s+(?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", text)
    return int(m[1] or 0) * 3600 + int(m[2] or 0) * 60 + float(m[3]) if m else None


class Collector:
    """Stands in for Client during planning passes. Cached answers return; others are queued."""

    def __init__(self, client):
        self.client, self.queue, self.failed, self._lock = client, {}, {}, threading.Lock()

    def json(self, role, system, user, schema, images=(), case_id=None, stage="", max_tokens=2500):
        images = [Path(p) for p in images]
        key = self.client.digest(system, user, schema, images)
        saved = self.client.cached(key)
        if saved:
            return saved["data"], saved["call"]
        if self.failed.get(key, 0) >= 2:
            raise ModelError("no model answered this step")
        with self._lock:
            self.queue[key] = (role, system, user, schema, images, stage, max_tokens)
        raise Pending(stage)

    def batches(self):
        groups = {}
        for key, item in self.queue.items():
            role, system, _, schema, images, stage, _ = item
            alone = key if images or stage not in BATCH else ""
            groups.setdefault((role, stage, system, alone), []).append((key, item))
        for (_, stage, _, _), items in groups.items():
            size = BATCH.get(stage, 1)
            yield from (items[i:i + size] for i in range(0, len(items), size))

    def send(self, batch):
        """Answer one batch. Items that come back missing stay queued for the next pass."""
        role, system, _, schema, images, stage, max_tokens = batch[0][1]
        try:
            if len(batch) == 1:
                data, call = self.client.generate(role, system, batch[0][1][2], schema, images, max_tokens)
                answers = {0: data}
            else:
                user = json.dumps([{"item": n, "input": item[2]} for n, (_, item) in enumerate(batch)],
                                  ensure_ascii=False)
                wrapped = {"type": "object", "required": ["results"], "additionalProperties": False,
                           "properties": {"results": {"type": "array", "items": {
                               "type": "object", "required": ["item", "answer"],
                               "additionalProperties": False,
                               "properties": {"item": {"type": "integer"}, "answer": schema}}}}}
                data, call = self.client.generate(role, system + BATCH_NOTE, user, wrapped, (),
                                                  max_tokens * len(batch))
                answers = {r["item"]: r["answer"] for r in data["results"]}
        except ModelError as e:
            answers, call = {}, {"error": str(e)[:300]}
        share = {**call, "batch_size": len(batch), **{
            k: round(call[k] / len(batch)) for k in ("input_tokens", "output_tokens", "cached_tokens")
            if k in call}}
        for n, (key, _) in enumerate(batch):
            if n in answers:
                self.client.store(key, answers[n], share)
                self.client._record(share, None, stage, cached=False)
            else:
                self.failed[key] = self.failed.get(key, 0) + 1
        return stage, len(answers), len(batch), call
