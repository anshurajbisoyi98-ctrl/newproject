"""Ask a vision model from another provider to judge every placement rule again, and list disagreements.

    python3 code/evaluation/second_reader.py

Unlike the rest of the evaluator this reuses the agent's image loading and model client, because the
question is whether a different model sees the same thing. It never changes output.csv.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from agent import creative  # noqa: E402
from agent.data import Store  # noqa: E402
from agent.llm import Client, ModelError  # noqa: E402


class OtherModel:
    """Send every look to the second reviewer, whatever role was asked for."""

    def __init__(self, model):
        self.client = Client()
        self.client.roles["second_look"] = [tuple(model.split(":", 1))]

    def json(self, role, system, *args, **kwargs):
        return self.client.json("second_look", system + "\n\nYou are an independent auditor.", *args, **kwargs)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--traces", type=Path, default=HERE.parent.parent / "traces")
    p.add_argument("--report", type=Path, default=HERE / "second_reader.md")
    p.add_argument("--model", default="groq:qwen/qwen3.8-27b", help="provider:model")
    args = p.parse_args()
    store, reader = Store(HERE.parent.parent / "dataset"), OtherModel(args.model)
    requests = {q["case_id"]: q for q in store.requests()}
    rows, missed, models = [], [], Counter()
    for path in sorted(args.traces.glob("case_*.json"), key=lambda f: int(f.stem.split("_")[1])):
        trace = json.loads(path.read_text(encoding="utf-8"))["trace"]
        steps = {s["step"]: s for s in trace["steps"]}
        verdicts = steps.get("requirements", {}).get("verdicts")
        if not verdicts:
            continue
        case_id, contract = trace["case_id"], steps["interpret"]["contract"]
        groups = {}
        for scope in store.case_scopes(case_id):
            if scope["eligible"]:
                for d in store.scope_deliveries(scope["scope_id"]):
                    groups.setdefault(d["ad_id"], []).append(d)
        for rule in contract["creative_requirements"]:
            rule["ad_ids"] = rule["ad_ids"] or sorted(groups)
        ids = {a for r in contract["creative_requirements"] for a in r["ad_ids"]}
        views = {a: {"ad_id": a, "copy": store.ads[a]["ad_copy"], "cta": store.ads[a]["cta"]} for a in sorted(ids)}
        first = {a: w != "not_met" for a, w in creative.worst_verdicts(verdicts, ids).items()}
        try:
            worst, again, calls = creative.check_requirements(store, reader, requests[case_id], contract, views, groups)
        except ModelError as e:
            missed.append(case_id)
            print(case_id, "no answer:", str(e)[:120], flush=True)
            continue
        models.update(c["model"] for c in calls[-1:])
        second = {a: w != "not_met" for a, w in worst.items()}
        differ = sorted(a for a in ids if first.get(a, True) != second.get(a, True))
        rows.append((case_id, differ, {a: "can run" if first.get(a, True) else "rejected" for a in differ},
                     [v["evidence"] for v in again if v["ad_id"] in differ][:2]))
        print(case_id, "DIFFER" if differ else "agree", differ, flush=True)
    same = sum(not r[1] for r in rows)
    lines = ["# Second reader", "",
             f"{' and '.join(f'`{m}` ({n} cases)' for m, n in models.most_common())} judged the same frames and rules without seeing the agent's verdicts.",
             "", f"- Cases with a placement rule checked: {len(rows)}", f"- Same decision on every ad: {same}",
             f"- Different decision on at least one ad: {len(rows) - same}",
             f"- Not checked, because the free daily limit ran out or no answer came back: {len(missed)}", "",
             "Agreement isn't proof: both models can be wrong. The disagreements are the cases to read first.", "",
             "| Case | Ad | Agent's decision | What the second reader saw |", "| --- | --- | --- | --- |"]
    for case_id, differ, said, seen in rows:
        if differ:
            lines.append(f"| {case_id} | {', '.join(differ)} | {', '.join(said.values())} | "
                         f"{' '.join(seen).replace('|', '/')[:300]} |")
    args.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{same} of {len(rows)} agree; wrote {args.report}")


if __name__ == "__main__":
    main()
