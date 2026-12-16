"""The allocation rules, checked on the sample data."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from agent.data import Store  # noqa: E402
from agent.solver import solve  # noqa: E402

STORE = Store(ROOT / "dataset")


REQUESTS = {q["case_id"]: q for q in STORE.requests()}

# Worked out by hand from the figures in make_sample_data.py: {(ad, city): dollars}, then dollars held.
EXPECTED = {
    "case_01": ({("ad_01", "Leeds"): 100, ("ad_02", "Bristol"): 50}, 0),   # $4.00, then $6.25 a result
    "case_02": ({("ad_04", "Leeds"): 120}, 0),                             # no cap, so one ad takes it all
    "case_03": ({("ad_07", "Leeds"): 120, ("ad_08", "Bristol"): 80}, 0),
    "case_04": ({("ad_01", "Leeds"): 60, ("ad_02", "Bristol"): 30}, 0),
    "case_05": ({("ad_04", "Leeds"): 80}, 0),
    "case_06": ({("ad_07", "Leeds"): 110, ("ad_08", "Bristol"): 50}, 0),   # $15 an account beats both costs
    "case_07": ({("ad_01", "Leeds"): 90, ("ad_02", "Bristol"): 50}, 0),
    "case_08": ({("ad_04", "Leeds"): 70, ("ad_05", "Bristol"): 30}, 0),
    "case_09": ({("ad_08", "Leeds"): 110}, 0),                             # only 0 of 10 is inside 4%
    "case_10": ({("ad_01", "Leeds"): 130}, 0),
}


def placed(plan):
    return {(a["ad_variant_id"], STORE.scopes[a["scope"]["scope_id"]]["region"]): a["allocation_usd"]
            for a in plan["allocations"]}


@pytest.mark.parametrize("case_id", EXPECTED)
def test_plan_matches_the_hand_worked_answer(case_id):
    plan = solve(STORE, REQUESTS[case_id], {})
    assert (placed(plan), plan["unallocated"]) == EXPECTED[case_id]


def test_shared_cap_moves_money_to_no_other_ad():
    """Both usable ads share the $90, so the other $60 stays unspent."""
    contract = {"shared_caps": [{"ad_ids": ["ad_04", "ad_05"], "versions": [
        {"amount_usd": "90", "effective_on": "2026-11-18", "published_on": "2026-11-18"}]}]}
    plan = solve(STORE, REQUESTS["case_11"], contract)
    assert (placed(plan), plan["unallocated"]) == ({("ad_04", "Leeds"): 90}, 60)


def test_every_request_reconciles():
    for q in REQUESTS.values():
        plan = solve(STORE, q, {})
        spent = sum(a["allocation_usd"] for a in plan["allocations"])
        assert abs(spent + plan["unallocated"] - float(q["budget_usd"])) < 0.01


def test_split_deliveries_are_pooled():
    """One ad with two deliveries in one scope is judged on its combined cohort."""
    seen = 0
    for q in STORE.requests():
        for c in solve(STORE, q, {})["candidates"]:
            if len(c["deliveries"]) > 1 and c["rate"] is not None:
                seen += 1
                top = sum(r["numerator"] for r in c["secondary_reports"])
                assert c["rate"] == 100 * top / sum(r["denominator"] for r in c["secondary_reports"]) \
                    or abs(float(c["rate"]) - 100 * top / sum(
                        r["denominator"] for r in c["secondary_reports"])) < 1e-9
    assert seen


def package(name, *legs):
    keys = ("ad_id", "region", "spend_usd", "projected_outcomes", "projected_events",
            "projected_reviewed")
    return {"name": name, "legs": [dict(zip(keys, leg)) for leg in legs]}


def test_fixed_packages_use_combined_and_market_limits():
    """Two standalone buys pass at exactly 10% combined. A limit per market switches to the bundle."""
    q = {**REQUESTS["case_01"], "budget_usd": "120"}
    contract = {"per_market_limit_pct": None, "fixed_options": [
        package("solo one", ("ad_01", "Leeds", "70", 15, 3, 20)),
        package("solo two", ("ad_02", "Bristol", "50", 9, 1, 20)),
        package("bundle", ("ad_01", "Leeds", "45", 11, 1, 15), ("ad_02", "Bristol", "55", 8, 1, 15))]}
    assert solve(STORE, q, contract)["package"]["packages"] == ["solo one", "solo two"]
    contract["per_market_limit_pct"] = "8"
    assert solve(STORE, q, contract)["package"]["packages"] == ["bundle"]


def test_open_audit_clears_only_inside_the_worst_case():
    """With two unresolved items in 100, a 2% limit allows zero bad results so far and no more."""
    from agent.open_audit import bound
    request = {"question": "A fixed 100 group: 98 decided, two unresolved, {} bad. Spend if the worst case is inside.",
               "secondary_limit_pct": "2", "secondary_operator": "<="}
    rows = [{"ad_id": "ad_1", "secondary_reports": [{"denominator": 100}]}]
    for bad, clears in ((0, True), (1, False)):
        q = {**request, "question": request["question"].format(bad)}
        terms = {"found": True, "ad_id": "ad_1", "cohort": 100, "decided": 98, "bad_so_far": bad, "unresolved": 2,
                 "one_bad_each": True, "worst_case_allows_spend": True, "quote": "Spend if the worst case is inside."}
        assert bound(q, terms, rows)["clears_today"] is clears
        assert bound(q, {**terms, "decided": 97}, rows) is None
