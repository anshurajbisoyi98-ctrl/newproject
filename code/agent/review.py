"""Step 6. A model that did not write the text looks for statements the records contradict."""
import json
from fractions import Fraction
from math import ceil, floor

from .creative import prompt
from .data import number
from .interpret import S, arr, obj
from .solver import money

SCHEMA = obj(errors=arr(obj(statement=S, why=S)))


def checks(request, plan):
    """Counts and leftover room per candidate. The writer sees rates and caps; these settle what-if claims."""
    spent, in_scope = {}, {}
    for a in plan["allocations"]:
        scope, amount = a["scope"]["scope_id"], number(a["allocation_usd"])
        spent[a["ad_variant_id"], scope] = amount
        in_scope[scope] = in_scope.get(scope, 0) + amount
    limit, rows = number(request["secondary_limit_pct"]), []
    for c in (c for c in plan["candidates"] if c["eligible"]):
        row = {"ad_id": c["ad_id"], "region": c["region"], "scope_id": c["scope_id"]}
        if c["rate"] is not None:
            bad = sum(r["numerator"] for r in c["secondary_reports"])
            reviewed = sum(r["denominator"] for r in c["secondary_reports"])
            edge = Fraction(limit * reviewed, 100)
            row |= {"counted": bad, "reviewed": reviewed}
            if request["secondary_operator"] == "<=":
                row["more_bad_tolerated"] = max(0, floor(edge) - bad)
            else:
                row["more_failures_tolerated"] = max(0, bad - ceil(edge))
        room = [number(cap) - used for cap, used in (
            (c["limit"]["max_spend_usd"] if c["limit"] else None, spent.get((c["ad_id"], c["scope_id"]), 0)),
            (c["scope_cap"], in_scope.get(c["scope_id"], 0))) if cap is not None]
        rows.append(row | {"could_still_take_usd": money(max(0, min(room))) if room else None})
    return rows


def review(client, facts, request, plan, text, case_id, stage="review"):
    """Return the false statements found and the call record."""
    records = {k: v for k, v in facts.items() if k != "ads"}
    item = {"records": {**records, "checks": checks(request, plan)},
            "explanation": {"rationale": text["rationale"], "test_findings": text["analyzed"],
                            "proposed_test": text["proposed"]}}
    user = json.dumps(item, ensure_ascii=False, separators=(",", ":"), default=str)
    data, call = client.json("review", prompt("review"), user, SCHEMA, case_id=case_id, stage=stage, max_tokens=1500)
    return data["errors"], call
