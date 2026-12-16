"""Step 1. The model reads the request; code verifies each extracted rule against its source text."""
import re
from pathlib import Path

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


def arr(item):
    return {"type": "array", "items": item}


def opt(schema):
    return {"anyOf": [schema, {"type": "null"}]}


S, B, I = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}
NS, NI = {"type": ["string", "null"]}, {"type": ["integer", "null"]}
OP = {"type": "string", "enum": ["<=", ">="]}
SCHEMA = obj(
    shared_caps=arr(obj(ad_ids=arr(S), versions=arr(obj(
        amount_usd=S, effective_on=S, published_on=S, source_id=S, quote=S)))),
    min_confirmed_outcomes=opt(obj(value=I, source_id=S, quote=S)),
    booking_mode={"type": "string", "enum": ["divisible", "whole_block"]},
    per_ad_contribution=arr(obj(ad_id=S, amount_usd=S, already_net_of_incentive=B,
                                source_id=S, quote=S)),
    fixed_options=arr(obj(name=S, source_id=S, quote=S, legs=arr(obj(
        ad_id=S, region=S, spend_usd=S, projected_outcomes=I, projected_events=I,
        projected_reviewed=I)))),
    per_market_limit_pct=NS,
    extra_secondary_rules=arr(obj(metric=S, operator=OP, limit_pct=S, source_id=S, quote=S)),
    creative_requirements=arr(obj(requirement=S, ad_ids=arr(S), source_id=S, quote=S)),
    test_terms=arr(obj(slot=S, media_per_arm_usd=NS, setup_fee_usd=NS, total_cost_usd=NS,
                       needs_per_arm=NI, available_per_arm=NI, daily_per_arm=NI, settle_days=NI,
                       starts_on=NS, result_needed_by=NS, source_id=S, quote=S)),
    reference_delivery_id=NS,
    wants=obj(completed_comparison=B, proposed_test=B, creative_advice=B, peer_benchmark=B),
    conditional_instructions=arr(obj(condition=S, action=S)),
    must_answer=arr(S),
    suspicious_text=arr(S),
)


def sources(store, request):
    """The question plus each distinct limit note in force, with the ads it covers."""
    notes = {}
    for scope in store.case_scopes(request["case_id"]):
        for ad in sorted({d["ad_id"] for d in store.scope_deliveries(scope["scope_id"])}):
            limit = store.current_limit(scope["scope_id"], ad, request["as_of"])
            if limit and scope["eligible"]:
                note = notes.setdefault(limit["reason"], {
                    "source_id": limit["limit_id"], "ad_ids": [], "text": limit["reason"]})
                if ad not in note["ad_ids"]:
                    note["ad_ids"].append(ad)
    return list(notes.values())


def build_input(store, request, notes):
    ids = {d["ad_id"] for s in store.case_scopes(request["case_id"]) if s["eligible"]
           for d in store.scope_deliveries(s["scope_id"])}
    metrics = {r["metric"] for s in store.case_scopes(request["case_id"])
               for d in store.scope_deliveries(s["scope_id"])
               for r in store.secondary(d["delivery_id"], request["as_of"])}
    fields = {k: request[k] for k in ("as_of", "decision_deadline", "budget_usd", "objective",
                                      "success_event", "outcome_value_usd", "incentive_cost_usd",
                                      "secondary_metric", "secondary_operator", "secondary_limit_pct")
              if request[k]}
    return {"fields": fields, "eligible_ads": sorted(ids), "secondary_metrics": sorted(metrics),
            "notes": notes, "question": request["question"]}


def plain(text):
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"[\u2010-\u2015\"']", " ", text)  # quote marks and dashes get garbled in transit
    return re.sub(r"\s+", " ", text).strip().lower()


def numbers(text):
    return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}


def check(contract, request, notes, store):
    """Return problems: quotes not in the source, numbers not in the quote, unknown IDs."""
    texts = {"question": request["question"], **{n["source_id"]: n["text"] for n in notes}}
    case_ads = {d["ad_id"] for s in store.case_scopes(request["case_id"])
                for d in store.scope_deliveries(s["scope_id"])}
    problems = []

    def grounded(item, where, *values):
        source = texts.get(item["source_id"])
        if source is None:
            problems.append(f"{where}: unknown source_id {item['source_id']}")
            return
        if not item["quote"] or plain(item["quote"]) not in plain(source):
            problems.append(f"{where}: quote is not in {item['source_id']}")
        have = numbers(source) | {v for w, v in WORDS.items() if re.search(rf"\b{w}\b", source.lower())}
        for v in values:
            if v is not None and float(str(v).replace(",", "").lstrip("$")) not in have:
                problems.append(f"{where}: {v} is not stated in {item['source_id']}")

    def known(ads, where):
        for ad in ads:
            if ad not in case_ads:
                problems.append(f"{where}: {ad} is not in this case")

    for cap in contract["shared_caps"]:
        known(cap["ad_ids"], "shared_caps")
        for v in cap["versions"]:
            grounded(v, "shared_caps", v["amount_usd"])
            for day in (v["effective_on"], v["published_on"]):
                if day not in texts.get(v["source_id"], ""):
                    problems.append(f"shared_caps: date {day} is not stated")
    if contract["min_confirmed_outcomes"]:
        m = contract["min_confirmed_outcomes"]
        grounded(m, "min_confirmed_outcomes", m["value"])
    for c in contract["per_ad_contribution"]:
        known([c["ad_id"]], "per_ad_contribution")
        grounded(c, "per_ad_contribution", c["amount_usd"])
    for o in contract["fixed_options"]:
        known([leg["ad_id"] for leg in o["legs"]], "fixed_options")
        grounded(o, "fixed_options", *(leg[k] for leg in o["legs"] for k in (
            "spend_usd", "projected_outcomes", "projected_events", "projected_reviewed")))
    for e in contract["extra_secondary_rules"]:
        grounded(e, "extra_secondary_rules", e["limit_pct"])
        if e["metric"] == request["secondary_metric"]:
            problems.append("extra_secondary_rules: repeats the main secondary metric")
    for c in contract["creative_requirements"]:
        known(c["ad_ids"], "creative_requirements")
        grounded(c, "creative_requirements")
    for t in contract["test_terms"]:
        grounded(t, "test_terms", t["media_per_arm_usd"], t["setup_fee_usd"], t["total_cost_usd"],
                 t["needs_per_arm"], t["available_per_arm"], t["daily_per_arm"], t["settle_days"])
    ref = contract["reference_delivery_id"]
    if ref and ref not in request["question"]:
        problems.append("reference_delivery_id is not named in the question")
    return problems


def interpret(store, client, request):
    import json
    notes = sources(store, request)
    system = (PROMPTS / "interpreter.md").read_text(encoding="utf-8")
    payload = build_input(store, request, notes)
    user = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    contract, call = client.json("text", system, user, SCHEMA, case_id=request["case_id"],
                                 stage="interpret")
    problems, calls, repaired = check(contract, request, notes, store), [call], False
    if problems:
        fix = user + "\n\nYour previous contract failed these checks. Return a corrected contract.\n- " \
            + "\n- ".join(problems[:8]) + "\nPrevious: " + json.dumps(contract, separators=(",", ":"))
        contract, call = client.json("text", system, fix, SCHEMA, case_id=request["case_id"],
                                     stage="interpret_repair")
        calls.append(call)
        repaired, problems = True, check(contract, request, notes, store)
    return {"contract": contract, "notes": notes, "problems": problems, "repaired": repaired,
            "calls": calls}
