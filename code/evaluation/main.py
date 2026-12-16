"""Evaluate an agent run and write one verdict per request.

    python3 code/evaluation/main.py --output output.csv --traces traces/

Verdicts: PASS (checked, no defect), FAIL (a defect), REVIEW (a rule the tables cannot settle),
UNVERIFIED (no usable trace, so retrieval cannot be confirmed). A missing row is a FAIL.
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

from checks import check_row, is_defect
from recompute import COLUMNS, DATASET, Dataset, read_csv
from traps import score_traps

LAYERS = ("evidence", "reasoning", "decision")
OUTPUT_KEYS = {"output", "row", "final", "final_row", "output_row", "plan"}


def load_trace(folder, case_id):
    """(path, trace) for the JSON file named after the case, or (None, None)."""
    if folder is None:
        return None, None
    for path in sorted(Path(folder).rglob(f"*{case_id}*.json")):
        if re.search(rf"(?<![a-z0-9]){case_id}(?!\d)", path.stem):
            try:
                return path, json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                return path, None
    return None, None


def find_key(node, key):
    if isinstance(node, dict):
        if isinstance(node.get(key), dict):
            return node[key]
        node = list(node.values())
    if isinstance(node, list):
        return next((found for item in node if (found := find_key(item, key))), None)
    return None


def amount(text):
    return None if text is None else float(text)


def contract_terms(contract, as_of):
    """The agent's contract in the shape checks.py documents. Every number is still checked there."""
    if not contract or "wants" not in contract:
        return contract
    caps = []
    for cap in contract["shared_caps"]:
        live = [v for v in cap["versions"] if max(v["effective_on"], v["published_on"]) <= as_of]
        if live:
            newest = max(live, key=lambda v: v["effective_on"])
            caps.append({"ad_ids": cap["ad_ids"], "cap_usd": amount(newest["amount_usd"]),
                         "effective_on": newest["effective_on"]})
    minimum = contract["min_confirmed_outcomes"]
    terms = contract["test_terms"]
    return {
        "shared_caps": caps, "booking_mode": "fixed options" if contract["fixed_options"] else contract["booking_mode"],
        "min_confirmed_outcomes": minimum["value"] if minimum else None,
        "per_ad_contribution": [{"ad_id": c["ad_id"], "value_usd": amount(c["amount_usd"])}
                                for c in contract["per_ad_contribution"]],
        "secondary_rules": [{"metric": r["metric"], "operator": r["operator"], "limit": amount(r["limit_pct"])}
                            for r in contract["extra_secondary_rules"]],
        "test_terms": {"media_per_arm_usd": amount(terms[0]["media_per_arm_usd"]),
                       "fees_usd": amount(terms[0]["setup_fee_usd"])} if len(terms) == 1 else None}


def retrieved_ids(trace):
    """Every record ID in the trace, ignoring the final row the agent wrote."""
    if isinstance(trace, dict):
        trace = {k: v for k, v in trace.items() if k not in OUTPUT_KEYS}
    return set(re.findall(r"[a-z][a-z-]*_\d+", json.dumps(trace)))


def evaluate_case(data, case_id, rows, path, trace):
    """Return ({layer: verdict}, reason)."""
    if not rows:
        return dict.fromkeys(LAYERS, "FAIL"), "no row in the output"
    row = rows[0]
    findings = check_row(data, row, contract_terms(find_key(trace, "contract"), data.requests[case_id]["as_of"]))
    if len(rows) > 1:
        findings.append({"layer": "decision", "code": "duplicate_row", "detail": f"{len(rows)} rows"})
    if trace:
        seen = retrieved_ids(trace)
        unseen = [s for s in sources(row) if re.fullmatch(r"[a-z][a-z-]*_\d+", s) and s not in seen]
        if unseen:
            findings.append({"layer": "evidence", "code": "needs_review:not_in_trace",
                             "detail": f"{len(unseen)} cited IDs absent from the trace, such as {unseen[0]}"})
    verdicts = {}
    for layer in LAYERS:
        mine = [f for f in findings if f["layer"] == layer]
        verdicts[layer] = "FAIL" if any(map(is_defect, mine)) else "REVIEW" if mine else "PASS"
    if not trace and verdicts["evidence"] != "FAIL":
        verdicts["evidence"] = "UNVERIFIED"
    findings.sort(key=is_defect, reverse=True)
    reasons = [f"{f['code'].replace('needs_review:', 'review ')}: {f['detail']}" for f in findings[:3]]
    if len(findings) > 3:
        reasons.append(f"{len(findings) - 3} more")
    if not trace:
        reasons.append("trace unreadable or empty" if path else "no trace")
    return verdicts, "; ".join(reasons) or passed_summary(data, row)


def sources(row):
    try:
        return [str(e.get("source_id")) for e in json.loads(row["evidence_refs_json"])]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def passed_summary(data, row):
    budget = float(data.requests[row["case_id"]]["budget_usd"])
    used = budget - float(row["unallocated_budget_usd"])
    return (f"${used:g} of ${budget:g} funded, {len(json.loads(row['decision_metrics_json']))} metric rows "
            f"recomputed, {len(sources(row))} sources dated by the cutoff")


def clean(text):
    return re.sub(r"\s+", " ", str(text)).replace("|", "/")[:400]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True, help="the agent's output.csv")
    parser.add_argument("--traces", help="directory with one JSON trace per case, named after the case ID")
    parser.add_argument("--traps", nargs=2, metavar=("TRAPS_JSON", "PREDICTED_CSV"))
    parser.add_argument("--dataset", default=DATASET)
    parser.add_argument("--report", default=Path(__file__).with_name("evaluation.md"))
    args = parser.parse_args()

    data = Dataset(args.dataset)
    requested = [r["case_id"] for r in read_csv(data.folder / "marketing_requests.csv")]
    output = read_csv(args.output)
    by_case = {}
    for row in output:
        by_case.setdefault(row.get("case_id"), []).append(row)

    tally, lines = {layer: Counter() for layer in LAYERS}, []
    for case_id in requested:
        path, trace = load_trace(args.traces, case_id)
        verdicts, reason = evaluate_case(data, case_id, by_case.get(case_id, []), path, trace)
        for layer in LAYERS:
            tally[layer][verdicts[layer]] += 1
        where = path.relative_to(args.traces) if path else "missing"
        lines.append(f"| {case_id} | {' | '.join(verdicts.values())} | {clean(reason)} | {where} |")

    report = ["# Evaluation", "",
              "Written by `code/evaluation/main.py`, which recomputes each case from the raw files and does not "
              "import the agent. REVIEW marks a rule stated only in prose or visible only in a creative. "
              "It is not a pass.", "",
              f"- Requests: {len(requested)}. Rows in the output: {len(output)}. "
              f"Missing: {sum(c not in by_case for c in requested)}. Unexpected: {len(by_case.keys() - set(requested))}."]
    header = list(output[0]) if output else []
    if header != COLUMNS:
        report.append("- The output header does not match the contract." if output else "- The output has no rows.")
    report += ["", "| Layer | PASS | FAIL | REVIEW | UNVERIFIED |", "| --- | --- | --- | --- | --- |"]
    report += [f"| {layer} | " + " | ".join(str(tally[layer][v]) for v in ("PASS", "FAIL", "REVIEW", "UNVERIFIED"))
               + " |" for layer in LAYERS]
    if args.traps:
        results = score_traps(*args.traps)
        report += ["", "## Traps", "", f"{sum(r['passed'] for r in results)} of {len(results)} passed.", ""]
        report += [f"- {'PASS' if r['passed'] else 'FAIL'} {r['trap']} ({r['case_id']}): {r['reason']}" for r in results]
    report += ["", "## Verdicts", "", "| Case | Evidence | Reasoning | Decision | Reason | Trace |",
               "| --- | --- | --- | --- | --- | --- |", *lines]
    Path(args.report).write_text("\n".join(report) + "\n", encoding="utf-8")
    for layer in LAYERS:
        print(layer, dict(tally[layer]))
    print("wrote", args.report)


if __name__ == "__main__":
    main()
