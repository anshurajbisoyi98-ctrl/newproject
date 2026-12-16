"""Works out every memo a second time from the raw CSV text. Shares no code with code/memo/.

    python3 code/evaluation/memo_check.py            # 200 generated cases

The Beta quantile here comes from numerical integration, not from a binomial sum.
"""
import csv
import io
import math
import sys
from datetime import date, timedelta
from fractions import Fraction as F
from pathlib import Path


def quantile(a, b, p=0.9, steps=4000):
    """Simpson's rule on the Beta density, then a straight line inside the step that crosses p."""
    top = lambda x: (a * math.log(x) if a else 0) + (b * math.log(1 - x) if b else 0) if 0 < x < 1 else -math.inf
    peak = top(a / (a + b)) if a and b else 0
    density = lambda x: (1.0 if (x == 0 and not a) or (x == 1 and not b) else math.exp(top(x) - peak) if 0 < x < 1 else 0)
    h, total = 1 / steps, [0.0]
    for i in range(steps):
        total.append(total[-1] + h / 6 * (density(i * h) + 4 * density((i + .5) * h) + density((i + 1) * h)))
    goal = p * total[-1]
    i = next(i for i, t in enumerate(total) if t >= goal)
    return (i - 1 + (goal - total[i - 1]) / (total[i] - total[i - 1])) * h


def rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def expected(case):
    """{ad set: (verdict, amount)} and what waits."""
    today, files = date.fromisoformat(case["as_of"]), case["files"]
    leads = "leads" in files
    fate, seen_on = {}, {}
    for r in rows(files["leads" if leads else "courier"]):
        seen = r["Reviewed on" if leads else "Status date"]
        word = r["Lead status" if leads else "Delivery status"]
        known = seen and date.fromisoformat(seen) <= today
        seen_on[r["Lead ID" if leads else "Order number"]] = date.fromisoformat(seen) if known else None
        fate[r["Lead ID" if leads else "Order number"]] = \
            {"Delivered": 1, "Qualified": 1, "RTO Delivered": 0, "Not qualified": 0}.get(word) if known else None
    book, waits = {}, {0: [], 1: []}
    for r in rows(files["leads" if leads else "orders"]):
        key, day = r["Lead ID" if leads else "Order number"], date.fromisoformat(r["Lead date" if leads else "Order date"])
        book.setdefault(r["Ad set name"], []).append((fate[key], 1 if leads else F(r["Total"]), day))
        if fate[key] is not None:
            waits[fate[key]].append((seen_on[key] - day).days)
    mean = lambda x: F(sum(x), len(x))
    late = None  # orders placed up to this day have had time to come back, when returns are the slow ones
    if len(waits[0]) >= 5 and len(waits[1]) >= 5 and mean(waits[0]) - mean(waits[1]) > 1:
        nth = -(-9 * len(waits[0]) // 10)
        late = today - timedelta(days=sorted(waits[0])[nth - 1])
    limit, budget = F(str(case["limit"])), F(case["budget"])
    any_matched, funded, out = any(book.get(m["Ad set name"]) for m in rows(files["meta"])), [], {}
    for m in rows(files["meta"]):
        name, spend = m["Ad set name"], F(m["Amount spent (INR)"])
        mine = book.get(name, [])
        won, lost = [v for f, v, _ in mine if f == 1], [v for f, v, _ in mine if f == 0]
        waiting = [v for f, v, _ in mine if f is None]
        out[name] = ["wait", 0]
        if not any_matched or 10 * len(mine) < 6 * int(m["Results"]) or not won + lost:
            continue
        result = lambda rate: (lambda good: (spend / good if leads else good / spend) if good else None)(
            sum(won) + sum(waiting) * (1 - rate))
        meets = lambda r: r is not None and (r <= limit if leads else r >= limit)
        high = quantile(len(lost), len(won)) if waiting else 0
        if waiting and late:
            old = [f for f, _, d in mine if d <= late]
            high = max(high, quantile(old.count(0), old.count(1)))
        worst = result(F(high))
        if not meets(result(0)):
            out[name][0] = "skip"
            continue
        if not meets(worst):
            continue
        out[name][0] = "move" if len(won + lost) >= 20 else "test"
        room = [budget]
        if name in case["caps"]:
            room.append(F(case["caps"][name]))
        if case["double"]:
            span = (date.fromisoformat(m["Reporting ends"]) - date.fromisoformat(m["Reporting starts"])).days + 1
            room.append(spend / span * 2 * case["days_left"])
        if out[name][0] == "test":
            room.append((20 - len(won + lost)) * spend / len(mine))
        funded.append((worst if leads else -worst, name, min(room)))
    tenth, left = budget / 10, budget
    for wanted in ("test", "move"):
        for _, name, room in sorted(funded):
            if out[name][0] == wanted:
                amount = math.floor(min(room, left, tenth if wanted == "test" else left))
                out[name][1], left = amount, left - amount
                tenth -= amount if wanted == "test" else 0
    return {k: tuple(v) for k, v in out.items()}, left


def engine(case):
    """The product's own answer, in the same shape."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from memo.decide import Rules, decide
    from memo.importer import load_case
    loaded = load_case({k: v.encode() for k, v in case["files"].items()}, date.fromisoformat(case["as_of"]))
    keys = {a.name: k for k, a in loaded.ad_sets.items()}
    plan = decide(loaded, Rules(F(str(case["limit"])), case["metric"], {keys[n]: F(v) for n, v in case["caps"].items()},
                                case["double"]), case["budget"], case["days_left"])
    return {r["ad_set"].name: (r["verdict"], r["amount"]) for r in plan["rows"]}, plan["waits"]


def main():
    from memo_cases import make
    wrong, seen = [], {}
    for seed in range(1, 201):
        case = make(seed)
        ours, theirs = engine(case), expected(case)
        for verdict, _ in theirs[0].values():
            seen[verdict] = seen.get(verdict, 0) + 1
        if ours != theirs:
            wrong.append((case["id"], ours, theirs))
    for w in wrong[:5]:
        print(*w, sep="\n   ")
    print(f"200 cases, {len(wrong)} disagreements. Verdicts seen: {seen}")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
