"""Build output.csv for every marketing request. See README.md for options."""
import argparse
import csv
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from agent.data import Store
from agent.llm import BudgetExceeded, Client, Collector, Pending
from agent.pipeline import Agent

ROOT = Path(__file__).resolve().parents[1]
COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def cell(row, name):
    value = row[name]
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) if name.endswith("_json") \
        else value


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", default=ROOT / "dataset", type=Path)
    p.add_argument("--requests", default="marketing_requests.csv")
    p.add_argument("--output", default=ROOT / "output.csv", type=Path)
    p.add_argument("--traces", default=ROOT / "traces", type=Path)
    p.add_argument("--cases", nargs="*", help="run only these case IDs")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--cap-usd", type=float, default=15.0, help="stop before spending more than this")
    p.add_argument("--offline", action="store_true", help="use cached model answers only")
    p.add_argument("--fresh", action="store_true", help="ignore finished traces and redo every case")
    return p.parse_args()


def gather(store, client, requests, workers):
    """Answer every model step in batches. Each pass runs the pipeline until it needs a new answer."""
    collector = Collector(client)
    for turn in range(1, 16):
        collector.queue.clear()
        agent = Agent(store, collector)
        waiting = 0
        try:
            agent.prepare()
        except Pending:
            waiting = len(requests)
        if not waiting:
            for request in requests:
                try:
                    agent.run(request)
                except Pending:
                    waiting += 1
        if not collector.queue:
            return
        batches = list(collector.batches())
        print(f"pass {turn}: {waiting} cases waiting, {len(collector.queue)} answers needed "
              f"in {len(batches)} requests", flush=True)
        with ThreadPoolExecutor(workers) as pool:
            for stage, got, asked, call in pool.map(collector.send, batches):
                note = call.get("error") or call.get("model")
                print(f"  {stage}: {got}/{asked} {note}", flush=True)


def main():
    args = arguments()
    store = Store(args.dataset)
    requests = [r for r in store.requests(args.requests) if not args.cases or r["case_id"] in args.cases]
    client = Client(cap_usd=args.cap_usd, offline=args.offline)
    agent = Agent(store, client)
    args.traces.mkdir(parents=True, exist_ok=True)

    def saved(case_id):
        path = args.traces / f"{case_id}.json"
        if args.fresh or not path.exists():
            return None
        old = json.loads(path.read_text(encoding="utf-8"))
        return None if old["trace"]["degraded"] else old["row"]

    rows = {r["case_id"]: saved(r["case_id"]) for r in requests}
    todo = [r for r in requests if rows[r["case_id"]] is None]
    print(f"{len(requests)} requests, {len(requests) - len(todo)} already finished")
    if not args.offline and todo:
        gather(store, client, todo, args.workers)
        client.offline = True  # everything that could be answered is now cached
    agent.prepare()
    degraded, stopped = [], None
    with ThreadPoolExecutor(args.workers) as pool:
        jobs = {pool.submit(agent.run, r): r["case_id"] for r in todo}
        for n, job in enumerate(as_completed(jobs), 1):
            case_id = jobs[job]
            try:
                row, trace = job.result()
            except BudgetExceeded as e:
                stopped = str(e)
                continue
            rows[case_id] = row
            (args.traces / f"{case_id}.json").write_text(json.dumps(
                {"row": row, "trace": trace}, ensure_ascii=False, indent=1, default=str),
                encoding="utf-8")
            if trace["degraded"]:
                degraded.append(case_id)
            if n % 25 == 0 or n == len(todo):
                print(f"{n}/{len(todo)} done, ${client.spent:.3f} spent, {len(degraded)} flagged", flush=True)
    missing = [c for c, row in rows.items() if row is None]
    with open(args.output, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows([cell(row, c) for c in COLUMNS] for row in rows.values() if row)
    unique = {json.dumps(c, sort_keys=True): c for c in client.calls
              if c["stage"] in ("definitions", "catalog")}  # work shared by many cases, counted once
    if unique:
        (args.traces / "shared-calls.json").write_text(
            json.dumps(list(unique.values()), indent=1), encoding="utf-8")
    print(f"wrote {len(rows) - len(missing)} rows to {args.output}")
    if degraded:
        print("flagged:", " ".join(sorted(degraded)[:40]))
    if missing:
        sys.exit(f"{len(missing)} cases have no answer. {stopped or ''}")


if __name__ == "__main__":
    main()
