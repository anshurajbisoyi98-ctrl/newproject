"""Step 4 input. Collects the verified facts the writer may use, with every number already computed."""
from datetime import date, timedelta
from fractions import Fraction

from .creative import clock
from .data import number
from .solver import money, read_outcome, read_rate


def r2(x):
    return None if x is None else round(float(x), 2)


def candidate_view(c, request):
    view = {"ad_id": c["ad_id"], "scope_id": c["scope_id"], "region": c["region"],
            "spend_usd": money(c["spend"]), "qualifying_outcomes": c["outcomes"],
            "outcome_status": c["outcome_status"], "cost_per_outcome_usd": r2(c["cost"]),
            "secondary_rate_pct": r2(c["rate"]), "secondary_status": c["rate_status"],
            "meets_limit": c["meets_limit"], "result": c["reason"] or "funded or next in line"}
    if request["objective"] == "net_value":
        view["net_value_usd"] = r2(c["net"])
    if c["limit"]:
        view["ad_limit"] = {"source_id": c["limit"]["limit_id"],
                            "max_spend_usd": c["limit"]["max_spend_usd"]}
    if "block_price" in c:
        view["block"] = {"price_usd": money(c["block_price"]), "projected_outcomes": c["projected"],
                         "projected_net_usd": r2(c.get("projected_net"))}
    due = {r["settles_on"] for r in c["outcome_reports"] + c["secondary_reports"]
           if r["settles_on"] and (r.get("count", 0) is None or r.get("numerator", 0) is None)}
    if due:
        view["pending_until"] = max(due)
    return view


def audit_view(audit):
    """The range an open audit can still end in, with rates as plain numbers."""
    return audit and {k: r2(v) if k.endswith("_pct") else v for k, v in audit.items()}


def arm_differences(store, as_of, groups):
    """What differs between the arms according to the ad and delivery records, not the test's label."""
    def seen(rows, read):
        return sorted({read(store.deliveries[r["delivery_id"]]) for r in rows})

    def window(d):
        parts = store.segments(d["delivery_id"], as_of)
        return (f"{clock(min(p['segment_start_ms'] for p in parts))}-"
                f"{clock(max(p['segment_end_ms'] for p in parts))}") if parts else "not recorded"

    reads = {
        "ad copy": lambda d: store.ads[d["ad_id"]]["ad_copy"],
        "call to action": lambda d: store.ads[d["ad_id"]]["cta"] or "none",
        "artwork": lambda d: (store.ads[d["ad_id"]]["media_path"] or "none").split("/")[-1],
        "playback window": window,
        "market or audience": lambda d: " / ".join(
            str(store.scopes[d["scope_id"]][k]) for k in ("region", "audience", "channel")),
    }
    found = []
    for element, read in reads.items():
        values = {arm: seen(rows, read) for arm, rows in sorted(groups.items())}
        if len({tuple(v) for v in values.values()}) > 1:
            found.append({"element": element, **{arm: " | ".join(v) for arm, v in values.items()}})
    return found


def reading(differs, arms):
    """The strongest claim the records allow before anyone reads the assignment notes."""
    names = [d["element"] for d in differs]
    if any(a["outcome_status"] != "confirmed" or a["qualifying_outcomes"] is None for a in arms):
        return "An arm's outcome is still pending, so the test can't settle the question yet."
    if len(names) > 1:
        return (f"The arms differ in {', '.join(names)}, so the result belongs to the whole version "
                "and not to one element.")
    if names and names[0] in ("artwork", "playback window"):
        return ("Viewers saw different footage or artwork, so the result belongs to that whole "
                "presentation and not to one detail in it.")
    return (f"Only the {names[0] if names else 'recorded change'} differs, so a clean random assignment "
            "would support crediting it, for this audience and market only.")


def comparison_view(store, request, arms, comparison_id, authoritative):
    """Per-arm results for a completed test, pooled over the arm's deliveries."""
    as_of, groups = request["as_of"], {}
    for a in arms:
        groups.setdefault(a["arm_id"], []).append(a)
    out = []
    for arm_id, rows in sorted(groups.items()):
        ds = [store.deliveries[r["delivery_id"]] for r in rows]
        spend = sum((number(d["spend_usd"]) for d in ds), Fraction(0))
        _, n, status = read_outcome(store, ds, request["success_event"], as_of, authoritative)
        _, rate, rate_status = read_rate(store, ds, request["secondary_metric"], as_of)
        arm = {"arm_id": arm_id, "ads": sorted({d["ad_id"] for d in ds}),
               "deliveries": [d["delivery_id"] for d in ds], "spend_usd": money(spend),
               "qualifying_outcomes": n, "outcome_status": status,
               "cost_per_outcome_usd": r2(spend / n) if n else None,
               "secondary_rate_pct": r2(rate), "secondary_status": rate_status,
               "changed": sorted({r["changed_element"] for r in rows if r["changed_element"]}),
               "assignment": sorted({r["assignment_method"] for r in rows if r["assignment_method"]})}
        if request["objective"] == "net_value" and n is not None:
            unit = number(request["outcome_value_usd"])
            if unit is not None:
                arm["net_value_usd"] = r2(
                    (unit - (number(request["incentive_cost_usd"]) or 0)) * n - spend)
        out.append(arm)
    view = {"comparison_id": comparison_id, "arms": out}
    if len(out) == 2 and all(a["qualifying_outcomes"] and a["cost_per_outcome_usd"] for a in out) \
            and all(a["outcome_status"] == "confirmed" for a in out):
        low, high = sorted(out, key=lambda a: a["cost_per_outcome_usd"])
        if low["cost_per_outcome_usd"] < high["cost_per_outcome_usd"]:
            view["lower_cost_arm"] = low["arm_id"]
        if low["spend_usd"] == high["spend_usd"] and low["qualifying_outcomes"] > high["qualifying_outcomes"]:
            view["more_outcomes_at_equal_spend_pct"] = r2(
                Fraction(100 * low["qualifying_outcomes"], high["qualifying_outcomes"]) - 100)
    differs = arm_differences(store, as_of, groups)
    return {**view, "differs": differs, "reading": reading(differs, out),
            "held_fixed": sorted({a["held_fixed"] for a in arms if a["held_fixed"]})}


def slot_view(term, unallocated):
    """Arithmetic for one proposed test slot."""
    media, fee, total = (number(term[k]) for k in ("media_per_arm_usd", "setup_fee_usd",
                                                   "total_cost_usd"))
    cost = total if media is None else 2 * media + (fee or 0)
    view = {"slot": term["slot"], "source_id": term["source_id"]}
    if cost is not None:
        view.update(estimated_cost_usd=money(cost), available_for_test_usd=unallocated,
                    fits_budget=cost <= number(unallocated))
    need, have = term["needs_per_arm"], term["available_per_arm"]
    if need is not None and have is not None:
        view["enough_people"] = have >= need
        view.update(needs_per_arm=need, available_per_arm=have)
    daily, start, end = term["daily_per_arm"], term["starts_on"], term["result_needed_by"]
    if need and daily and start and end:
        try:
            last = date.fromisoformat(start) + timedelta(days=-(-need // daily) - 1)
            settled = last + timedelta(days=term["settle_days"] or 0)
            view["settles_on"], view["fits_deadline"] = str(settled), settled <= date.fromisoformat(end)
            view["result_needed_by"] = end
        except ValueError:
            pass
    return view


def build(store, request, contract, plan, views, notes, authoritative):
    as_of, case_id = request["as_of"], request["case_id"]
    eligible = [c for c in plan["candidates"] if c["eligible"]]
    deliveries = [d["delivery_id"] for c in plan["candidates"] for d in c["deliveries"]]
    wants = contract["wants"]
    facts = {
        "case_id": case_id, "question": request["question"], "as_of": as_of,
        "decision_deadline": request["decision_deadline"], "budget_usd": money(number(request["budget_usd"])),
        "objective": request["objective"], "success_event": request["success_event"],
        "secondary_limit": f"{request['secondary_metric']} {request['secondary_operator']} "
                           f"{request['secondary_limit_pct']}%",
        "must_answer": contract["must_answer"], "wants": wants,
        "conditional_instructions": contract["conditional_instructions"],
        "allocation": plan["allocations"], "unallocated_usd": plan["unallocated"],
        "candidates": [candidate_view(c, request) for c in eligible],
        "excluded_markets": [{"scope_id": s["scope_id"], "region": s["region"],
                              "audience": s["audience"], "os": s["os"]}
                             for s in store.case_scopes(case_id) if not s["eligible"]],
        "scopes": [{"scope_id": s["scope_id"], "region": s["region"], "audience": s["audience"],
                    "channel": s["channel"], "os": s["os"], "cap_usd": s["max_spend_usd"]}
                   for s in store.case_scopes(case_id) if s["eligible"]],
        "limit_notes": notes,
    }
    if plan["package"]:
        facts["booked_packages"], facts["package_options"] = plan["package"], contract["fixed_options"]
    comparisons = store.comparisons(deliveries, as_of)
    if comparisons and (wants["completed_comparison"] or wants["proposed_test"]):
        facts["completed_comparisons"] = [
            comparison_view(store, request, arms, i, authoritative) for i, arms in comparisons.items()]
    segments = []
    for c in eligible:
        for d in c["deliveries"]:
            for s in store.segments(d["delivery_id"], as_of):
                starts = s["playbacks_at_start"]
                segments.append({
                    "source_id": s["segment_report_id"], "ad_id": c["ad_id"], "region": c["region"],
                    "range": f"{clock(s['segment_start_ms'])}-{clock(s['segment_end_ms'])}",
                    "starts": starts, "ends": s["playbacks_at_end"], "cta_clicks": s["cta_clicks"],
                    "clicks_per_100_starts": r2(Fraction(100 * s["cta_clicks"], starts))
                    if starts and s["cta_clicks"] is not None else None})
    if segments:
        facts["video_segments"] = segments
    if contract["test_terms"]:
        facts["test_slots"] = [slot_view(t, plan["unallocated"]) for t in contract["test_terms"]]
    if views:
        facts["ads"] = list(views.values())
    ref = store.deliveries.get(contract["reference_delivery_id"] or "")
    if ref:
        scope, ad = store.scopes[ref["scope_id"]], store.ads[ref["ad_id"]]
        facts["reference"] = {
            "delivery_id": ref["delivery_id"], "ad_id": ad["ad_id"], "ad_source": ad["ad_source"],
            "brand": ad["brand"], "spend_usd": ref["spend_usd"], "delivery_date": ref["delivery_date"],
            "eligible_scope": scope["eligible"] == 1,
            "region": scope["region"], "audience": scope["audience"], "os": scope["os"],
            "outcomes": [{"source_id": o["report_id"], "event": o["event"], "count": o["count"],
                          "definition": o["measurement_definition"]}
                         for o in store.outcomes(ref["delivery_id"], as_of)]}
    return facts
