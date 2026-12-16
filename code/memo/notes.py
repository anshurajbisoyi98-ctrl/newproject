"""Reads the client's note into rules. The model proposes; code drops any rule the note doesn't support."""
import json
import re
import threading
from fractions import Fraction
from pathlib import Path

from agent.interpret import B, S, arr, obj, opt, plain
from agent.llm import ModelError

# Someone is waiting on the page, so these are models that answer in seconds, fastest first
READERS = [("groq", "openai/gpt-oss-120b"), ("gemini", "gemini-3.5-flash-lite"),
           ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b")]
WAIT_SECONDS = 30
PROMPT = Path(__file__).resolve().parents[1] / "prompts/memo_rules.md"
SCHEMA = obj(
    limit=opt(obj(metric={"type": "string", "enum": ["roas", "cost_per_order", "cost_per_lead"]}, value=S, quote=S)),
    caps=arr(obj(ad_set=S, amount=S, quote=S)),
    no_more_than_double=obj(applies=B, quote=opt(S)),
    min_orders=opt(obj(value=S, quote=S)),
)
WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}
WORDS |= {"ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "das": 10, "twenty": 20, "thirty": 30, "fifty": 50}
TIMES = {"k": 1000, "thousand": 1000, "hazar": 1000, "hazaar": 1000, "lakh": 100000, "lac": 100000, "l": 100000}
# Words that usually mean a sentence is a rule, so it must not vanish if nothing was taken from it
RULE_WORDS = re.compile(r"\d|\b(?:limit|cap|max|min|only|under|below|above|least|most|never|don'?t|do not|not|stop|pause|"
                        r"double|avoid|mat|nahi|nahin|sirf|bas|zyada|jyada|kam|upar|neeche|niche|band)\b", re.I)


def numbers(text):
    """Every number stated, with 30k and 2 lakh written out, and small number words."""
    found = set()
    for n, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*([a-z]+)?", text.casefold()):
        value = Fraction(n.replace(",", ""))
        found.add(value * TIMES.get(unit, 1))
    return found | {Fraction(v) for w, v in WORDS.items() if re.search(rf"\b{w}\b", text.casefold())}


def sentences(note):
    return [s.strip() for s in re.split(r"(?<=[.!?।])\s+|\n+", note) if s.strip()]


def check(found, note, names, budget=None):
    """Split the model's answer into rules the note supports and reasons the rest were dropped.

    A sentence that only repeats the budget isn't listed as unread.
    """
    kept, dropped = {"limit": None, "caps": [], "no_more_than_double": None, "min_orders": None}, []

    def holds(quote, what, value=None):
        if not quote or len(plain(quote)) < 3 or plain(quote) not in plain(note):
            dropped.append(f"{what}: its quote isn't in the note")
            return None
        if value is None:
            return True
        try:
            number = Fraction(str(value).replace(",", ""))
        except (ValueError, ZeroDivisionError):
            number = None
        if number is None or number <= 0 or number not in numbers(quote):
            dropped.append(f"{what}: {str(value)[:20]} isn't a number in the words it quotes")
            return None
        return number

    if item := found["limit"]:
        if value := holds(item["quote"], "limit", item["value"]):
            kept["limit"] = {"metric": item["metric"], "value": value, "quote": item["quote"]}
    for item in found["caps"]:
        if item["ad_set"] not in names:
            dropped.append(f"cap: there's no ad set called \"{item['ad_set'][:60]}\"")
        elif value := holds(item["quote"], f"cap on {item['ad_set']}", item["amount"]):
            kept["caps"].append({"ad_set": item["ad_set"], "amount": value, "quote": item["quote"]})
    item = found["no_more_than_double"]
    if item["applies"] and holds(item["quote"], "no more than double"):
        kept["no_more_than_double"] = {"quote": item["quote"]}
    if item := found["min_orders"]:
        value = holds(item["quote"], "minimum orders", item["value"])
        if value and value == int(value):
            kept["min_orders"] = {"value": int(value), "quote": item["quote"]}
    quotes = [plain(q["quote"]) for q in (kept["limit"], *kept["caps"], kept["no_more_than_double"], kept["min_orders"]) if q]
    unread = [s for s in sentences(note) if RULE_WORDS.search(s)
              and not any(q in plain(s) or plain(s) in q for q in quotes)
              and not (numbers(s) == {budget} and not RULE_WORDS.search(re.sub(r"\d", "", s)))]
    return {**kept, "dropped": dropped, "unread": unread}


def read_note(client, note, names, budget=None):
    """Only the note and the ad set names are sent. Raises agent.llm.ModelError when no model can answer."""
    user = json.dumps({"note": note, "ad_sets": names}, ensure_ascii=False)
    # generate() and not json(), which would save the client's words in the disk cache
    client.roles["note"] = READERS
    answer = []

    def call():
        try:
            answer.append(client.generate("note", PROMPT.read_text(encoding="utf-8"), user, SCHEMA, max_tokens=2500)[0])
        except Exception as e:  # handed to the page below, which falls back to the form
            answer.append(e)
    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(WAIT_SECONDS)
    if not answer:
        raise ModelError("no answer in time")
    if isinstance(answer[0], Exception):
        raise answer[0]
    return check(answer[0], note, names, budget)
