"""Step 4. The model explains the plan; code assembles the row and adds the base evidence."""
import json

from .creative import prompt
from .data import number
from .dossier import r2
from .interpret import NS, S, arr, obj
from .solver import money

SCHEMA = obj(
    rationale=S,
    creative_recommendations=arr(obj(ad_variant_id=NS, element=S, proposed_change=S,
                                     reference=NS, reason=S, source_id=S)),
    analyzed=arr(obj(comparison_id=S, varied=arr(S), held_fixed=arr(S), finding=S)),
    proposed=arr(obj(arms=arr(S), varied=arr(S), held_fixed=arr(S), decision_rule=S, slot=NS)),
    evidence=arr(obj(source_id=S, detail=S)),
)


def words(name):
    return name.replace("_", " ").capitalize()


def metric_rows(request, plan):
    limit = money(number(request["secondary_limit_pct"]))
    rows = []
    for c in plan["candidates"]:
        if not c["eligible"]:
            continue
        value = {"net_value": c["net"], "max_confirmed_outcomes": c["outcomes"]}.get(
            request["objective"], c["cost"])
        status = c["outcome_status"]
        if value is None and status == "confirmed":
            status = "unavailable"  # zero outcomes: no cost per outcome exists
        rows.append({
            "ad_variant_id": c["ad_id"], "scope": {"scope_id": c["scope_id"]},
            "spend_usd": money(c["spend"]), "qualifying_outcomes": c["outcomes"],
            "primary": {"name": request["objective"], "value": r2(value),
                        "unit": "count" if request["objective"] == "max_confirmed_outcomes" else "USD",
                        "status": status},
            "secondary": {"name": request["secondary_metric"], "value": r2(c["rate"]),
                          "unit": "percent", "status": c["rate_status"],
                          "operator": request["secondary_operator"], "limit": limit,
                          "meets_limit": c["meets_limit"]}})
    return rows


def base_evidence(store, request, plan):
    """The records behind every number in the row, written by code so they cannot drift."""
    event, metric = words(request["success_event"]), words(request["secondary_metric"])
    refs = [(request["case_id"], f"Budget ${money(number(request['budget_usd']))}, objective "
             f"{request['objective']}, {metric} {request['secondary_operator']} "
             f"{request['secondary_limit_pct']}%, cutoff {request['as_of']}.")]
    seen = set()
    for c in (c for c in plan["candidates"] if c["eligible"]):
        if c["scope_id"] not in seen:
            seen.add(c["scope_id"])
            cap = store.scopes[c["scope_id"]]["max_spend_usd"]
            refs.append((c["scope_id"], f"Eligible placement in {c['region']}. "
                         + ("No placement cap." if cap is None else f"Cap ${money(number(cap))}.")))
        for o in c["outcome_reports"]:
            refs.append((o["report_id"], f"{c['ad_id']} in {c['region']}: " + (
                f"{event} count pending, due {o['settles_on'] or 'date not given'}."
                if o["count"] is None else f"{o['count']} x {event.lower()}.")))
        for s in c["secondary_reports"]:
            refs.append((s["report_id"], f"{c['ad_id']} in {c['region']}: " + (
                f"{metric} pending, due {s['settles_on'] or 'date not given'}."
                if s["numerator"] is None else
                f"{metric} {s['numerator']} of {s['denominator']}.")))
        if c["limit"] and c["limit"]["max_spend_usd"] is not None:
            refs.append((c["limit"]["limit_id"], f"{c['ad_id']} limit in {c['region']} is "
                         f"${money(number(c['limit']['max_spend_usd']))} from "
                         f"{c['limit']['effective_on']}."))
        for d in c["deliveries"]:
            refs.append((d["delivery_id"], f"{c['ad_id']} ran in {c['region']} on {d['delivery_date']}."
                         f" ${money(number(d['spend_usd']))} spent, {d['impressions']:,} impressions,"
                         f" {d['clicks']:,} clicks."))
    return refs


def assemble(store, request, contract, plan, facts, text):
    comparisons = []
    arms = {c["comparison_id"]: [a["arm_id"] for a in c["arms"]]
            for c in facts.get("completed_comparisons", [])}
    for a in text["analyzed"]:
        comparisons.append({"status": "analyzed", "comparison_id": a["comparison_id"],
                            "arms": arms.get(a["comparison_id"], []), "varied": a["varied"],
                            "held_fixed": a["held_fixed"], "finding": a["finding"]})
    slots = {s["slot"]: s for s in facts.get("test_slots", [])}
    for p in text["proposed"]:
        item = {"status": "proposed", "comparison_id": None, "arms": p["arms"],
                "varied": p["varied"], "held_fixed": p["held_fixed"],
                "decision_rule": p["decision_rule"]}
        slot = slots.get(p["slot"]) or (next(iter(slots.values())) if len(slots) == 1 else {})
        for k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline",
                  "needs_per_arm", "available_per_arm", "settles_on"):
            if k in slot:
                item[k] = slot[k]
        comparisons.append(item)
    refs = base_evidence(store, request, plan)
    refs += [(c["comparison_id"], "Completed comparison: " + ", ".join(c["varied"])[:160])
             for c in comparisons if c["status"] == "analyzed"]
    refs += [(c["source_id"], c["reference"] or c["element"])
             for c in text["creative_recommendations"]]
    refs += [(e["source_id"], e["detail"]) for e in text["evidence"]]
    refs += [(v["ad_id"], f"{v['brand']} copy, button and linked creative.")
             for v in facts.get("ads", [])]
    merged = {}
    for source, detail in refs:
        merged.setdefault(source, detail)
    return {
        "case_id": request["case_id"], "allocations_json": plan["allocations"],
        "unallocated_budget_usd": plan["unallocated"],
        "decision_metrics_json": metric_rows(request, plan),
        "creative_recommendations_json": text["creative_recommendations"],
        "comparisons_json": comparisons,
        "evidence_refs_json": [{"source_id": s, "detail": d} for s, d in merged.items()],
        "rationale": " ".join(text["rationale"].split())}


def write(client, facts, case_id, problems=None, previous=None):
    user = json.dumps(facts, ensure_ascii=False, separators=(",", ":"), default=str)
    if problems:
        user += ("\n\nYour previous answer failed these checks. Return a corrected answer.\n- "
                 + "\n- ".join(problems[:8]) + "\nPrevious: "
                 + json.dumps(previous, ensure_ascii=False, separators=(",", ":")))
    system = prompt("writer") + (prompt("comparison") if facts.get("completed_comparisons") else "")
    return client.json("write", system, user, SCHEMA, case_id=case_id,
                       stage="write_repair" if problems else "write", max_tokens=3000)


def plain_text(request, plan, facts):
    """Used only when no model is reachable. The trace marks these rows."""
    names = [f"{a['ad_variant_id']} in {a['scope']['scope_id']} for ${a['allocation_usd']}"
             for a in plan["allocations"]]
    body = "Fund " + " and ".join(names) + "." if names else \
        "Hold the budget: no option has settled results that pass every limit."
    return {"rationale": f"{body} ${plan['unallocated']} stays unallocated.",
            "creative_recommendations": [], "analyzed": [], "proposed": [], "evidence": []}
