"""Scores the memo on generated cases, where the final fate of every order is known.

    python3 code/evaluation/memo_score.py            # the engine and two spreadsheet habits, no model
    python3 code/evaluation/memo_score.py --first    # the first 40 held-out cases, which led to the slow-returns rule
    python3 code/evaluation/memo_score.py --model    # also a single-prompt model on 40 cases, if .env holds a key

The engine gets each case's rules in structured form, as if entered in the page's form. The model gets the client's
note and the raw files. Reading the note is therefore not part of the engine's score.
"""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from fractions import Fraction as F
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from memo_cases import HELD_OUT, make  # noqa: E402
from memo_check import engine, expected, rows  # noqa: E402

SECOND = range(20001, 20201)  # not run until the slow-returns rule was committed

PROMPT = """You help a media buyer place the ad budget they have left. You get a client's note, today's date, the days the
budget has to last, and CSV exports. Orders in transit may still come back. Decide how many whole rupees each ad set gets
now and how much waits. Follow the client's rules. Doubling is judged on average daily spend in the export."""


def room(case, meta):
    """The most each ad set may take under the client's own rules."""
    out = {}
    for m in meta:
        span = (date.fromisoformat(m["Reporting ends"]) - date.fromisoformat(m["Reporting starts"])).days + 1
        limits = [F(case["budget"])] + ([F(case["caps"][m["Ad set name"]])] if m["Ad set name"] in case["caps"] else [])
        if case["double"]:
            limits.append(F(m["Amount spent (INR)"]) / span * 2 * case["days_left"])
        out[m["Ad set name"]] = int(min(limits))
    return out


def habit(case, settled_only):
    """Rank ad sets on what the buyer sees, fund those that pass the limit, best first, inside the caps.

    settled_only False: trusts Meta, so every reported result counts. True: ignores orders still open.
    """
    meta, leads = rows(case["files"]["meta"]), "leads" in case["files"]
    caps, seen = room(case, meta), {}
    for m in meta:
        name, spend = m["Ad set name"], F(m["Amount spent (INR)"])
        price = case["truth"][name]["price"]  # Meta reports the value of every order placed
        if settled_only:
            fate = {r["Order number"]: r for r in rows(case["files"]["courier"])} if not leads else None
            mine = [r for r in rows(case["files"]["leads" if leads else "orders"]) if r["Ad set name"] == name]
            state = [(r["Lead status"], r["Reviewed on"]) if leads else
                     (fate[r["Order number"]]["Delivery status"], fate[r["Order number"]]["Status date"]) for r in mine]
            count = sum(s in ("Delivered", "Qualified") and d <= case["as_of"] for s, d in state)
        else:
            count = int(m["Results"])
        seen[name] = (spend / count if count else None) if leads else count * price / spend
    limit, left, plan = F(str(case["limit"])), case["budget"], {}
    ok = [n for n, v in seen.items() if v is not None and (v <= limit if leads else v >= limit)]
    for n in sorted(ok, key=lambda n: seen[n] if leads else -seen[n]):
        plan[n] = min(left, caps[n])
        left -= plan[n]
    return plan


def ask(client, case):
    names = list(case["truth"])
    schema = {"type": "object", "additionalProperties": False, "required": ["allocations"], "properties": {
        "allocations": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                   "required": ["ad_set", "amount"], "properties": {
                                                       "ad_set": {"type": "string"}, "amount": {"type": "integer"}}}}}}
    user = json.dumps({"today": case["as_of"], "days_left": case["days_left"], "note": case["note"], **case["files"]})
    answer, _ = client.json("text", PROMPT, user, schema, case_id=case["id"], stage="memo_baseline", max_tokens=8000)
    return {a["ad_set"]: max(0, a["amount"]) for a in answer["allocations"] if a["ad_set"] in names}


def grade(case, plan):
    """Where the money went, judged on how every order finally ended."""
    leads, limit = case["metric"] == "cost_per_lead", case["limit"]
    good = {n for n, t in case["truth"].items() if t["result"] is not None
            and (t["result"] <= limit if leads else t["result"] >= limit)}
    caps = room(case, rows(case["files"]["meta"]))
    return {"moved": sum(plan.values()), "to_bad": sum(v for n, v in plan.items() if n not in good),
            "could": min(case["budget"], sum(caps[n] for n in good)), "to_good": sum(v for n, v in plan.items() if n in good),
            "broke": any(v > caps[n] for n, v in plan.items()) or sum(plan.values()) > case["budget"]}


def report(name, cases, plans):
    marks = [grade(c, p) for c, p in zip(cases, plans)]
    total = {k: sum(m[k] for m in marks) for k in marks[0]}
    unsafe = sum(m["to_bad"] > 0 for m in marks)
    print(f"| {name} | {total['moved']:,} | {total['to_bad'] / max(1, total['moved']):.0%} | {unsafe} of {len(cases)} "
          f"| {total['to_good'] / total['could']:.0%} | {total['broke']} |")
    return marks


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", nargs="?", const="text", choices=["text", "review", "nvidia"],
                   help="the model role to compare: text (default), review (the largest NVIDIA model) or nvidia (the faster one)")
    p.add_argument("--first", action="store_true")
    args = p.parse_args()
    cases = json.loads(HELD_OUT.read_text(encoding="utf-8")) if args.first else [make(s) for s in SECOND]
    answers = [engine(c) for c in cases]
    print(f"Independent checker agrees on {sum(a == expected(c) for a, c in zip(answers, cases))} of {len(cases)} cases.\n")
    print("| Method | Rupees moved | Went to ad sets that finally miss the limit | Cases where that happened "
          "| Share of the good money it found | Cases breaking a rule |\n|---|---|---|---|---|---|")
    ours = report("This engine", cases, [{n: v for n, (_, v) in a[0].items()} for a in answers])
    from memo import config
    usual, config.SLOWER_DAYS = config.SLOWER_DAYS, 10 ** 6
    report("This engine without the slow-returns rule", cases, [{n: v for n, (_, v) in engine(c)[0].items()} for c in cases])
    config.SLOWER_DAYS = usual
    report("Trust Meta's numbers", cases, [habit(c, False) for c in cases])
    report("Count settled orders only", cases, [habit(c, True) for c in cases])
    if args.model:
        env = ROOT / ".env"
        if not env.exists() or not any(line.partition("=")[2].strip() for line in env.read_text().splitlines()
                                       if "API_KEY" in line and not line.startswith("#")):
            sys.exit("\nThe single-prompt model was not run: .env has no key.")
        from agent.llm import Client, ModelError
        client = Client(cap_usd=2)
        client.roles["text"] = client.roles["write"][:1] if args.model == "nvidia" else client.roles[args.model]

        def attempt(case):
            try:
                return ask(client, case)
            except ModelError as e:
                return print(f"{case['id']}: no answer ({str(e)[-160:]})", file=sys.stderr)
        with ThreadPoolExecutor(4) as pool:
            plans = list(pool.map(attempt, cases[:40]))
        done = [i for i, plan in enumerate(plans) if plan is not None]
        if not done:
            sys.exit("\nThe model answered none of the cases.")
        print(f"\nThe model answered {len(done)} of 40 cases. On those same cases:\n")
        report("Single-prompt model", [cases[i] for i in done], [plans[i] for i in done])
        report("This engine", [cases[i] for i in done], [{n: v for n, (_, v) in answers[i][0].items()} for i in done])
        print(f"\nModel: {', '.join(sorted({c['model'] for c in client.calls}))}. Cost ${client.spent:.3f}.")
    else:
        print("\nThe single-prompt model was not run. Use --model with a key in .env.")
    misses = [(c["id"], m["to_bad"], m["moved"]) for c, m in zip(cases, ours) if m["to_bad"]]
    print(f"\nCases where the engine moved money to an ad set that finally missed the limit: {len(misses)}", *misses[:8])


if __name__ == "__main__":
    main()
