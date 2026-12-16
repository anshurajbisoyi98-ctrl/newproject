"""Prove the checks: correct plans give no defects, and each planted error is caught.

    python3 code/evaluation/selftest.py
"""
import copy
import json
import tempfile
from pathlib import Path

from checks import check_row, is_defect
from recompute import COLUMNS, NO_TERMS, Dataset, frac, primary_value, question_terms, shown, solve
from traps import build_traps, score_traps, write_csv


def codes(data, row, contract=None):
    return {f["code"] for f in check_row(data, row, contract) if is_defect(f)}


def corruptions(data, row):
    """(expected code, altered row) pairs made from one correct plan."""
    cells = {c: json.loads(row[c]) for c in row if c.endswith("_json")}
    request = data.requests[row["case_id"]]
    funded = cells["allocations_json"][0]

    def edit(code, column, change, **other):
        value = copy.deepcopy(cells[column])
        change(value)
        return code, {**row, column: json.dumps(value), **other}

    metric = lambda field, key, value: lambda rows: rows[0][field].update({key: value})
    late = next(s for s, (d, owner) in data.sources.items() if owner == row["case_id"] and d and d > request["as_of"])
    foreign = next(s for s, (_, owner) in data.sources.items() if owner not in (None, row["case_id"]))
    elsewhere = next(s for s, v in data.scopes.items() if v["case_id"] != row["case_id"])
    closed = next(c for c in data.candidates(row["case_id"], False) if not c["eligible"])
    failing = next(c for c in data.candidates(row["case_id"]) if c["meets_limit"] is False)
    pending = next(c for c in data.candidates(row["case_id"]) if c["rate_status"] == "pending")
    peer = next(a for a, v in data.ads.items() if v["ad_source"] == "peer")
    swap = lambda ad, scope: lambda rows: rows[0].update(ad_variant_id=ad, scope={"scope_id": scope})
    test = {"status": "proposed", "comparison_id": None, "arms": ["a", "b"], "varied": ["opening"],
            "held_fixed": ["audience"], "decision_rule": "Switch if cheaper."}
    other_test = next(iter(data.tests))
    left = float(row["unallocated_budget_usd"])
    yield "bad_json", {**row, "comparisons_json": "{}"}
    yield "bad_json", {**row, "allocations_json": "[{"}
    yield "budget_mismatch", {**row, "unallocated_budget_usd": str(left + 1)}
    yield edit("over_scope_cap", "allocations_json", lambda r: r[0].update(allocation_usd=funded["allocation_usd"] + 1))
    yield edit("over_budget", "allocations_json", lambda r: r[0].update(allocation_usd=9999))
    yield edit("peer_funded", "allocations_json", swap(peer, funded["scope"]["scope_id"]))
    yield edit("unknown_id", "allocations_json", swap("ad_0", funded["scope"]["scope_id"]))
    yield edit("foreign_scope", "allocations_json", swap(funded["ad_variant_id"], elsewhere))
    yield edit("ineligible_scope", "allocations_json", swap(closed["ad_id"], closed["scope_id"]))
    yield edit("fails_limit", "allocations_json", swap(failing["ad_id"], failing["scope_id"]))
    yield edit("unsettled_funded", "allocations_json", swap(pending["ad_id"], pending["scope_id"]))
    yield edit("not_best_plan", "allocations_json", lambda r: r.clear(), unallocated_budget_usd=request["budget_usd"])
    yield edit("missing_metric_row", "decision_metrics_json", lambda r: r.pop())
    yield edit("primary_value", "decision_metrics_json", metric("primary", "value", 0.01))
    yield edit("primary_status", "decision_metrics_json", metric("primary", "status", "pending"))
    yield edit("secondary_value", "decision_metrics_json",
               lambda r: next(m for m in r if m["secondary"]["value"] is not None)["secondary"].update(value=99.5))
    yield edit("wrong_limit", "decision_metrics_json", metric("secondary", "limit", 99))
    yield edit("meets_limit", "decision_metrics_json", metric("secondary", "meets_limit", "yes"))
    yield edit("late_source", "evidence_refs_json", lambda r: r.append({"source_id": late, "detail": "x"}))
    yield edit("foreign_source", "evidence_refs_json", lambda r: r.append({"source_id": foreign, "detail": "x"}))
    yield edit("unknown_source", "evidence_refs_json", lambda r: r.append({"source_id": "outcome-report_0", "detail": "x"}))
    yield edit("uncited_support", "evidence_refs_json", lambda r: r.clear())
    yield edit("bad_proposal", "comparisons_json", lambda r: r.append({**test, "comparison_id": "ab-test_x"}))
    yield edit("bad_proposal", "comparisons_json", lambda r: r.append({**test, "decision_rule": ""}))
    yield edit("bad_comparison", "comparisons_json", lambda r: r.append({**test, "held_fixed": []}))
    yield edit("test_cost", "comparisons_json", lambda r: r.append(
        {**test, "estimated_cost_usd": left + 10, "available_for_test_usd": left, "fits_budget": True}))
    yield edit("unknown_comparison", "comparisons_json", lambda r: r.append(
        {**test, "status": "analyzed", "comparison_id": "ab-test_0", "finding": "x"}))
    yield edit("foreign_comparison", "comparisons_json", lambda r: r.append(
        {**test, "status": "analyzed", "comparison_id": other_test, "finding": "x"}))
    yield "no_rationale", {**row, "rationale": " "}
    yield "long_rationale", {**row, "rationale": "word " * 61}


def row_for(case_id, plan, budget, evidence=(), comparisons=()):
    rows = [{"ad_variant_id": a, "scope": {"scope_id": s}, "allocation_usd": float(v)} for (a, s), v in plan.items()]
    return {**dict.fromkeys(COLUMNS, "[]"), "case_id": case_id, "allocations_json": json.dumps(rows),
            "unallocated_budget_usd": float(budget - sum(plan.values())), "rationale": "x",
            "evidence_refs_json": json.dumps(list(evidence)), "comparisons_json": json.dumps(list(comparisons))}


def correct_row(data, case_id):
    """A complete, correct output row for one request, built from the evaluator's own recompute."""
    request, terms = data.requests[case_id], question_terms(data.requests[case_id])
    plan, metrics, cited = solve(data, case_id, terms), [], []
    for c in data.candidates(case_id):
        value = primary_value(request, c, terms)
        metrics.append({
            "ad_variant_id": c["ad_id"], "scope": {"scope_id": c["scope_id"]},
            "primary": {"name": request["objective"], "value": shown(value), "unit": "USD", "status": c["outcome_status"]},
            "secondary": {"name": request["secondary_metric"], "value": shown(c["rate"]), "unit": "percent",
                          "status": c["rate_status"], "operator": request["secondary_operator"],
                          "limit": float(request["secondary_limit_pct"]), "meets_limit": c["meets_limit"]}})
        cited += [{"source_id": s, "detail": "x"} for s in (*c["outcome_ids"], *c["rate_ids"])]
    row = row_for(case_id, plan, frac(request["budget_usd"]), cited)
    return {**row, "unallocated_budget_usd": str(row["unallocated_budget_usd"]),
            "decision_metrics_json": json.dumps(metrics)}


def check_traps(folder):
    """A rule-following answer passes every trap and the tempting answer fails every one."""
    path = build_traps(folder)
    data, right, wrong = Dataset(folder), [], []
    for t in json.loads(path.read_text()):
        case_id, budget = t["case_id"], frac(data.requests[t["case_id"]]["budget_usd"])
        terms = dict(NO_TERMS)
        if t["trap"] == "shared_cap":
            total = sum(a["allocation_usd"] for a in t["expected_allocation"])
            terms["shared_caps"] = [(frozenset(a["ad_variant_id"] for a in t["expected_allocation"]), frac(total))]
        finding = {"comparison_id": t["comparison"], "finding": "x"}
        right.append(row_for(case_id, solve(data, case_id, terms), budget,
                             comparisons=[{**finding, "varied": ["copy", "media"]}]))
        tempting = t["trapped_allocation"] if t["trapped_allocation"] is not None else t["expected_allocation"]
        wrong.append(row_for(case_id, {(a["ad_variant_id"], a["scope_id"]): frac(a["allocation_usd"]) for a in tempting},
                             budget, comparisons=[{**finding, "varied": ["opening line"]}]))
    results = []
    for name, rows in (("right", right), ("wrong", wrong)):
        write_csv(Path(folder) / f"{name}.csv", rows)
        results.append(score_traps(path, Path(folder) / f"{name}.csv"))
    return results


def main():
    data, problems = Dataset(), []
    plans = [correct_row(data, case_id) for case_id in data.requests]
    defects = {r["case_id"]: found for r in plans if (found := codes(data, r))}
    print(f"correct plans: {len(plans)}, with defects: {defects or 0}")
    problems += list(defects)

    for row in plans:
        try:
            cases = list(corruptions(data, row))
            break
        except (StopIteration, RuntimeError, IndexError):
            continue
    else:
        raise LookupError("no sample request supports every corruption")
    missed = [code for code, bad in cases if code not in codes(data, bad)]
    print(f"planted errors in {row['case_id']}: {len(cases)}, missed: {missed or 0}")
    problems += missed

    with tempfile.TemporaryDirectory() as folder:
        right, wrong = check_traps(folder)
    print(f"traps: {len(right)}, correct plan passes {sum(r['passed'] for r in right)}, "
          f"tempting plan passes {sum(r['passed'] for r in wrong)}")
    problems += [r for r in right if not r["passed"]] + [r for r in wrong if r["passed"]]
    if problems:
        raise SystemExit(f"FAILED: {problems}")


if __name__ == "__main__":
    main()
