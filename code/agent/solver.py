"""Turns verified evidence plus the interpreted contract into an allocation. No model calls here."""
from fractions import Fraction
from itertools import combinations
from math import floor

from .data import latest, number

ZERO = Fraction(0)


def money(x):
    x = round(float(x), 2)
    return int(x) if x == int(x) else x


def passes(rate, operator, limit):
    return rate <= limit if operator == "<=" else rate >= limit


def read_rate(store, deliveries, metric, as_of):
    """Pooled rate over one ad's deliveries in one scope. Any open part leaves it pending."""
    rows = [latest(store.secondary(d["delivery_id"], as_of, metric), as_of) for d in deliveries]
    if any(r is None for r in rows):
        return [r for r in rows if r], None, "unavailable"
    if any(r["numerator"] is None for r in rows):
        return rows, None, "pending"
    reviewed = sum(r["denominator"] for r in rows)
    if not reviewed:
        return rows, None, "unavailable"
    return rows, Fraction(100 * sum(r["numerator"] for r in rows), reviewed), "confirmed"


def read_outcome(store, deliveries, event, as_of, authoritative):
    rows = [latest([o for o in store.outcomes(d["delivery_id"], as_of, event)
                    if authoritative(o["measurement_definition"])], as_of) for d in deliveries]
    if any(r is None for r in rows):
        return [r for r in rows if r], None, "unavailable"
    if any(r["count"] is None for r in rows):
        return rows, None, "pending"
    return rows, sum(r["count"] for r in rows), "confirmed"


def unit_value(request, contract, ad_id):
    """Contribution per outcome. Signed per-ad terms replace the request-level value."""
    incentive = number(request["incentive_cost_usd"]) or ZERO
    for term in contract.get("per_ad_contribution", []):
        if term["ad_id"] == ad_id:
            amount = number(term["amount_usd"])
            return amount if term["already_net_of_incentive"] else amount - incentive
    value = number(request["outcome_value_usd"])
    return None if value is None else value - incentive


def build_candidates(store, request, contract, authoritative=lambda definition: True):
    as_of, rows = request["as_of"], []
    for scope in store.case_scopes(request["case_id"]):
        by_ad = {}
        for d in store.scope_deliveries(scope["scope_id"]):
            by_ad.setdefault(d["ad_id"], []).append(d)
        for ad_id, group in by_ad.items():
            out, count, out_status = read_outcome(
                store, group, request["success_event"], as_of, authoritative)
            sec, rate, sec_status = read_rate(
                store, group, request["secondary_metric"], as_of)
            limit = number(request["secondary_limit_pct"])
            spend = sum((number(d["spend_usd"]) for d in group), ZERO)
            value = unit_value(request, contract, ad_id)
            rows.append({
                "ad_id": ad_id, "scope_id": scope["scope_id"], "region": scope["region"],
                "eligible": scope["eligible"] == 1, "scope_cap": scope["max_spend_usd"], "deliveries": group, "spend": spend,
                "outcome_reports": out, "outcomes": count, "outcome_status": out_status,
                "secondary_reports": sec, "rate": rate, "rate_status": sec_status,
                "meets_limit": None if rate is None
                else passes(rate, request["secondary_operator"], limit),
                "margin": None if rate is None
                else (limit - rate if request["secondary_operator"] == "<=" else rate - limit),
                "cost": spend / count if count else None,
                "net": value * count - spend if value is not None and count is not None else None,
                "unit_value": value,
                "limit": store.current_limit(scope["scope_id"], ad_id, as_of),
            })
    return rows


def rejection(store, request, contract, c, creative):
    """First reason this candidate cannot be funded, or None."""
    if not c["eligible"]:
        return "scope is not eligible"
    if store.ads[c["ad_id"]]["ad_source"] != "campaign":
        return "peer ad"
    if c["outcome_status"] != "confirmed":
        return f"outcome count is {c['outcome_status']}"
    if not c["outcomes"]:
        return "settled count is zero"
    if c["rate_status"] != "confirmed" and not c.get("worst_case_clears"):
        return f"{request['secondary_metric']} is {c['rate_status']}"
    if c["rate_status"] == "confirmed" and not c["meets_limit"]:
        return f"{request['secondary_metric']} misses the client limit"
    for rule in contract.get("extra_secondary_rules", []):
        _, rate, status = read_rate(store, c["deliveries"], rule["metric"],
                                    request["as_of"])
        if rate is None:
            return f"{rule['metric']} is {status}"
        if not passes(rate, rule["operator"], number(rule["limit_pct"])):
            return f"{rule['metric']} misses its separate limit"
    minimum = contract.get("min_confirmed_outcomes")
    if minimum and c["outcomes"] < minimum["value"]:
        return f"{c['outcomes']} confirmed outcomes is below the required {minimum['value']}"
    if creative.get(c["ad_id"]) == "not_met":
        return "creative does not meet the placement requirement"
    if (request["objective"] == "net_value" and contract.get("booking_mode") != "whole_block"
            and (c["net"] is None or c["net"] <= 0)):
        return "net value is not positive"
    if c["limit"] and (c["limit"]["max_spend_usd"] == 0 or c["limit"]["remaining_capacity"] == 0):
        return "current limit allows no spend"
    return None


def rank_key(request, c, creative):
    """Lower is better: objective, then creative fit, then secondary margin, then a stable ID."""
    if request["objective"] == "net_value":
        primary = -(c["net"] if c["net"] is not None else ZERO) / c["spend"]
    else:
        primary = c["cost"]
    fit = 1 if creative.get(c["ad_id"]) == "unclear" else 0
    return primary, fit, -c["margin"], c["ad_id"], c["scope_id"]


def shared_rooms(contract, as_of):
    rooms = []
    for cap in contract.get("shared_caps", []):
        live = [v for v in cap["versions"]
                if v["effective_on"] <= as_of and v["published_on"] <= as_of]
        if live:
            newest = max(live, key=lambda v: v["effective_on"])
            rooms.append({"ads": set(cap["ad_ids"]), "room": number(newest["amount_usd"])})
    return rooms


def choose_block(request, options, scope_room):
    """Whole-block booking: at most one option, at its full signed price."""
    budget, best = number(request["budget_usd"]), None
    for c in options:
        signed = c["limit"]["max_spend_usd"] if c["limit"] else None
        price = number(signed) if signed is not None else budget  # else the block is the budget
        room = scope_room[c["scope_id"]]
        c["block_price"], c["projected"] = price, floor(price * c["outcomes"] / c["spend"])
        if c["unit_value"] is not None:
            c["projected_net"] = c["projected"] * c["unit_value"] - price
        if price > budget or (room is not None and price > room):
            c["reason"] = "block price does not fit"
        elif request["objective"] == "net_value" and c.get("projected_net", 0) <= 0:
            c["reason"] = "projected net value is not positive"
        else:
            score = (c["projected_net"] if request["objective"] == "net_value"
                     else Fraction(c["projected"]))
            key = (-score, price, c["ad_id"])
            if best is None or key < best[0]:
                best = (key, c)
    return [(best[1], best[1]["block_price"])] if best else []


def choose_packages(request, contract, options, scope_room):
    """Pick the best set of fixed packages, judging the limit on combined projected counts."""
    place = {(c["ad_id"], c["region"].lower()): c for c in options}
    budget, operator = number(request["budget_usd"]), request["secondary_operator"]
    limit, market = number(request["secondary_limit_pct"]), number(contract["per_market_limit_pct"])
    packages, best = contract["fixed_options"], None
    for size in range(1, len(packages) + 1):
        for chosen in combinations(packages, size):
            legs = [(place.get((leg["ad_id"], leg["region"].lower())), leg)
                    for p in chosen for leg in p["legs"]]
            spots = [(c["ad_id"], c["scope_id"]) for c, _ in legs if c]
            if len(spots) < len(legs) or len(set(spots)) < len(spots):
                continue  # a leg is not fundable, or two packages overlap
            spend = {}
            for c, leg in legs:
                spend[c["scope_id"]] = spend.get(c["scope_id"], ZERO) + number(leg["spend_usd"])
            rates = [Fraction(100 * leg["projected_events"], leg["projected_reviewed"]) for _, leg in legs]
            joint = Fraction(100 * sum(leg["projected_events"] for _, leg in legs),
                             sum(leg["projected_reviewed"] for _, leg in legs))
            total = sum(spend.values())
            if (total > budget or not passes(joint, operator, limit)
                    or any(scope_room[s] is not None and v > scope_room[s] for s, v in spend.items())
                    or any(c["limit"] and c["limit"]["max_spend_usd"] is not None
                           and number(leg["spend_usd"]) > number(c["limit"]["max_spend_usd"])
                           for c, leg in legs)
                    or (market is not None and not all(passes(r, operator, market) for r in rates))):
                continue
            count = sum(leg["projected_outcomes"] for _, leg in legs)
            key = (-count, total, [p["name"] for p in chosen])
            if best is None or key < best[0]:
                best = (key, legs, {"packages": [p["name"] for p in chosen], "projected_outcomes": count,
                                    "projected_rate_pct": round(float(joint), 2)})
    return ([(c, number(leg["spend_usd"])) for c, leg in best[1]], best[2]) if best else ([], None)


def solve(store, request, contract, creative=None, authoritative=lambda definition: True, audit=None):
    creative = creative or {}
    cands = build_candidates(store, request, contract, authoritative)
    for c in cands:
        if audit and c["ad_id"] == audit["ad_id"] and c["eligible"] and c["rate"] is None:
            c["worst_case_clears"] = audit["clears_today"]  # the rate itself stays pending
            c["margin"] = number(request["secondary_limit_pct"]) - audit["worst_case_pct"]
        c["reason"] = rejection(store, request, contract, c, creative)
    options = sorted((c for c in cands if c["reason"] is None),
                     key=lambda c: rank_key(request, c, creative))
    scope_room = {s["scope_id"]: number(s["max_spend_usd"])
                  for s in store.case_scopes(request["case_id"])}
    package = None
    if contract.get("fixed_options"):
        funded, package = choose_packages(request, contract, options, scope_room)
    elif contract.get("booking_mode") == "whole_block":
        funded = choose_block(request, options, scope_room)
    else:
        funded, left = [], number(request["budget_usd"])
        pools = shared_rooms(contract, request["as_of"])
        for c in options:
            caps = {"budget": left}
            if scope_room[c["scope_id"]] is not None:
                caps["scope cap"] = scope_room[c["scope_id"]]
            if c["limit"] and c["limit"]["max_spend_usd"] is not None:
                caps["ad limit"] = number(c["limit"]["max_spend_usd"])
            joint = [p for p in pools if c["ad_id"] in p["ads"]]
            for p in joint:
                caps["shared cap"] = min(p["room"], caps.get("shared cap", p["room"]))
            c["bound_by"], amount = min(caps.items(), key=lambda kv: kv[1])
            if amount <= 0:
                c["reason"] = f"no room left under the {c['bound_by']}"
                continue
            funded.append((c, amount))
            left -= amount
            if scope_room[c["scope_id"]] is not None:
                scope_room[c["scope_id"]] -= amount
            for p in joint:
                p["room"] -= amount
    total = sum((a for _, a in funded), ZERO)
    tie = len(options) > 1 and rank_key(request, options[0], {})[0] == rank_key(request, options[1], {})[0]
    return {
        "candidates": cands,
        "ranked": [(c["ad_id"], c["scope_id"]) for c in options],
        "allocations": [{"ad_variant_id": c["ad_id"], "scope": {"scope_id": c["scope_id"]},
                         "allocation_usd": money(a)} for c, a in funded],
        "unallocated": money(number(request["budget_usd"]) - total),
        "primary_tie": tie,
        "package": package,
    }
