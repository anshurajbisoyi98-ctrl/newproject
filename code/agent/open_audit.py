"""A count can be open and still be bounded. The model reads the audit terms; code works out the range."""
import json
import re
from fractions import Fraction
from math import floor

from .creative import prompt
from .data import number
from .interpret import B, I, S, obj
from .solver import passes

SCHEMA = obj(found=B, ad_id=S, cohort=I, decided=I, bad_so_far=I, unresolved=I, one_bad_each=B,
             worst_case_allows_spend=B, quote=S)


def squash(text):
    return " ".join(re.sub(r"[‘’]", "'", re.sub(r"[“”]", '"', text)).lower().split())


def bound(request, terms, candidates):
    """Best and worst final rate, or None when the stated terms don't match the question or the records."""
    rows = [c for c in candidates if c["ad_id"] == terms["ad_id"]]
    if not terms["found"] or not terms["one_bad_each"] or len(rows) != 1:
        return None
    sizes = [r["denominator"] for r in rows[0]["secondary_reports"]]
    said = {int(n) for n in re.findall(r"\d+", request["question"])}
    if (sizes != [terms["cohort"]] or terms["decided"] + terms["unresolved"] != terms["cohort"]
            or not {terms["cohort"], terms["decided"], terms["bad_so_far"]} <= said
            or not 0 <= terms["bad_so_far"] <= terms["decided"]
            or request["secondary_operator"] != "<="):
        return None
    limit, cohort = number(request["secondary_limit_pct"]), terms["cohort"]
    low = Fraction(100 * terms["bad_so_far"], cohort)
    high = Fraction(100 * (terms["bad_so_far"] + terms["unresolved"]), cohort)
    allowed = terms["worst_case_allows_spend"] and terms["quote"] and squash(terms["quote"]) in squash(request["question"])
    return {"ad_id": terms["ad_id"], "best_case_pct": low, "worst_case_pct": high,
            "more_bad_results_tolerated": floor(limit * cohort / 100) - terms["bad_so_far"],
            "unresolved": terms["unresolved"], "worst_case_inside_limit": passes(high, "<=", limit),
            "clears_today": bool(allowed) and passes(high, "<=", limit)}


def read(store, client, request, candidates):
    """Asks only when an eligible rate is pending and the request talks about a worst case."""
    waiting = [c for c in candidates if c["eligible"] and c["rate_status"] == "pending"]
    if not waiting or not re.search(r"worst[- ]case|unresolved", request["question"], re.I):
        return None, None
    user = json.dumps({"request": request["question"], "ads": [
        {"ad_id": c["ad_id"], "copy": store.ads[c["ad_id"]]["ad_copy"]} for c in waiting]}, ensure_ascii=False)
    terms, call = client.json("text", prompt("open_audit"), user, SCHEMA, case_id=request["case_id"],
                              stage="open_audit", max_tokens=600)
    return bound(request, terms, waiting), {"terms": terms, "calls": [call]}
