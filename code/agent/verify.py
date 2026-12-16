"""Step 5. Checks the written answer against the facts before it is accepted."""
import json
import re

ID = re.compile(r"\b(?:ad|scope|delivery|case|outcome-report|secondary-report|ad-limit|ab-test|"
                r"video-segment)_\d+\b")
NUMBER = re.compile(r"(?<![\w.])\$?(\d[\d,]*(?:\.\d+)?)(?![\w])")


def figures(text):
    text = ID.sub(" ", text)
    text = re.sub(r"\b\d{4}-\d\d-\d\d\b|\b\d{1,2}:\d{2}(?:\.\d+)?\b", " ", text)
    return {float(n.replace(",", "")) for n in NUMBER.findall(text)}


def allowed(facts):
    blob = json.dumps(facts, ensure_ascii=False, default=str)
    base = {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", blob)
            if n.replace(",", "").replace(".", "", 1).isdigit()}
    dates = {float(p) for d in re.findall(r"\d{4}-(\d\d)-(\d\d)", blob) for p in d}
    return base | dates | {0.0, 1.0, 2.0, 3.0, 7.0, 10.0, 100.0}


def supported(value, pool):
    return any(abs(value - p) <= 0.051 + 0.5 * (value == int(value) and value >= 20) for p in pool) \
        or any(abs(value - (a - b)) < 0.011 for a in pool for b in pool if a <= 1000 and b <= 1000)


def prune(contract, facts, text):
    """Drop parts nobody asked for and tests that are not on record. Returns what was removed."""
    wants, removed = contract["wants"], []
    tests = {c["comparison_id"] for c in facts.get("completed_comparisons", [])}
    kept = [a for a in text["analyzed"] if a["comparison_id"] in tests]
    if len(kept) < len(text["analyzed"]):
        removed.append("analyzed entry without a recorded comparison")
        text["analyzed"] = kept
    for part, wanted in (("proposed", wants["proposed_test"]),
                         ("creative_recommendations", wants["creative_advice"])):
        if text[part] and not wanted:
            removed.append(f"unrequested {part}")
            text[part] = []
    return removed


# Words in an assignment note that mean the arms can't be compared cleanly.
MIXED = re.compile(r"repeat shoppers|opt-in|never used|unlinked|legacy|cannot|still open|no cross-list", re.I)


def metric_name(facts):
    return facts["secondary_limit"].split()[0].replace("_", " ")


def misnamed(facts, words):
    """Rate names in the text that share no word with the case's own metric."""
    real = set(metric_name(facts).split()) - {"rate"}
    return sorted({m[0].lower() for m in re.finditer(r"\b([a-z-]+) rates?\b", words, re.I)
                   if m[1].lower() in KINDS and not any(w.startswith(m[1].lower().split("-")[0][:5]) for w in real)})


KINDS = {"return", "uninstall", "cancellation", "failure", "substitution", "rejection", "no-show",
         "misrouting", "misroute", "invalid", "late", "refund"}


def style(facts, text):
    """Wording a client would trip over. These ask for one rewrite but never flag a case."""
    notes, said = [], text["rationale"]
    left = float(facts["unallocated_usd"])
    if left <= 0 and re.search(r"\$0(?![\d.])|\b(?:no|zero) (?:\w+ )?(?:money|funds|budget)\b", said, re.I):
        notes.append("rationale: the budget is fully used, so leave out any remark about $0 or nothing being left")
    if left <= 0 and not notes and re.search(r"\b(?:remaining|leftover|left over|unspent|unallocated)\b", said, re.I):
        notes.append("rationale: the budget is fully used, so don't mention leftover money")
    if left > 0 and not re.search(r"unallocat|hold|held|left|leav|remain|unspent|balance|keep", said, re.I):
        notes.append(f"rationale: say that ${facts['unallocated_usd']} stays unspent and why")
    if re.search(r"\bscopes?\b|scope_\d|delivery_\d", said, re.I):
        notes.append("rationale: use region names and plain words, never 'scope' or a delivery ID")
    if re.search(r"\bsecondary\b", said + " ".join(a["finding"] for a in text["analyzed"]), re.I):
        notes.append(f"replace 'secondary' with the real name of the rate, {metric_name(facts)}")
    if re.search(r"\w\.(?:jpe?g|png|mp4)\b", json.dumps(text), re.I):
        notes.append("describe what the image or video shows instead of giving its file name")
    for a in text["analyzed"]:
        if re.search(r"delivery_\d", a["finding"], re.I):
            notes.append(f"analyzed {a['comparison_id']}: describe each version by what viewers saw, not a delivery ID")
    return notes


def check(store, request, contract, facts, text):
    problems, wants = [], contract["wants"]
    count = len(text["rationale"].split())
    if not 8 <= count <= 60:
        problems.append(f"rationale has {count} words; use 25 to 50")
    blob = json.dumps(facts, ensure_ascii=False, default=str)
    known = set(ID.findall(blob)) | {request["case_id"]}
    used = {e["source_id"] for e in text["evidence"]} \
        | {c["source_id"] for c in text["creative_recommendations"]} \
        | set(ID.findall(json.dumps(text, ensure_ascii=False)))
    for bad in sorted(used - known):
        problems.append(f"{bad} is not an ID in the input")
    pool = allowed(facts)
    spoken = [("rationale", text["rationale"])] + [("finding", a["finding"]) for a in text["analyzed"]]
    for where, words in spoken:
        for value in sorted(figures(words)):
            if not supported(value, pool):
                problems.append(f"{where}: {value:g} does not appear in the input")
    written = " ".join([text["rationale"], *(a["finding"] for a in text["analyzed"]),
                        *(p["decision_rule"] for p in text["proposed"])])
    for wrong in misnamed(facts, written):
        problems.append(f"'{wrong}' is not this client's rate; its name is {metric_name(facts)}")
    tests = {c["comparison_id"] for c in facts.get("completed_comparisons", [])}
    done = {a["comparison_id"] for a in text["analyzed"]}
    if wants["completed_comparison"]:
        problems += [f"analyzed: {t} is missing" for t in sorted(tests - done)]
    problems += [f"analyzed: {t} is not a comparison in the input" for t in sorted(done - tests)]
    recorded = {c["comparison_id"]: c for c in facts.get("completed_comparisons", [])}
    for a in text["analyzed"]:
        test = recorded.get(a["comparison_id"])
        if not test:
            continue
        where, said = f"analyzed {a['comparison_id']}", a["finding"].lower().replace("’", "'")
        if len(test["differs"]) > len(a["varied"]):
            problems.append(f"{where}: varied must list each of "
                            f"{', '.join(d['element'] for d in test['differs'])}")
        if len(test["differs"]) > 1 and not re.search(r"whole|settle|multiple|several|more than one|not (?:to )?(?:any )?(?:one|a single)", said):
            problems.append(f"{where}: several elements changed, so say the result belongs to the whole version")
        if "pending" in test["reading"] and not re.search(r"pending|can't settle|cannot settle", said):
            problems.append(f"{where}: an outcome is pending, so say the test can't settle the question")
        if any(MIXED.search(n) for arm in test["arms"] for n in arm["assignment"]) \
                and not re.search(r"(?:can't|cannot|not|doesn't) settle", said):
            problems.append(f"{where}: an assignment note shows mixed or unmatched people. Name that problem "
                            "and say the test can't settle the question")
        if re.search(r"\barm (?:a|b|1|2|one|two)\b|arm_0\d", said):
            problems.append(f"{where}: describe each arm by what it showed, not by a label")
        if not re.search(r"whole|credit|prove|support|settle|belong|attribut|caus|isolat", said):
            problems.append(f"{where}: end with what the test does and does not prove")
    if wants["proposed_test"] and len(text["proposed"]) != 1:
        problems.append("proposed: the client asked for one test")
    if not wants["proposed_test"] and text["proposed"]:
        problems.append("proposed: the client did not ask for a test; return []")
    for p in text["proposed"]:
        if len(p["arms"]) != 2 or len(p["varied"]) != 1 or not p["held_fixed"]:
            problems.append("proposed: use two arms, one varied element and what stays fixed")
        slots = {s["slot"] for s in facts.get("test_slots", [])}
        if slots and p["slot"] not in slots:
            problems.append(f"proposed: slot must be one of {sorted(slots)}")
    if wants["creative_advice"] and not text["creative_recommendations"]:
        problems.append("creative_recommendations: the client asked for creative advice")
    if not wants["creative_advice"] and text["creative_recommendations"]:
        problems.append("creative_recommendations: not requested; return []")
    for c in text["creative_recommendations"]:
        if c["ad_variant_id"] and c["ad_variant_id"] not in store.ads:
            problems.append(f"creative_recommendations: {c['ad_variant_id']} is not an ad")
    if re.search(r"statistically significant|\bp\s*[<=]", json.dumps(text)):
        problems.append("do not claim statistical significance")
    return problems
