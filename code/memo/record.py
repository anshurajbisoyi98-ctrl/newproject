"""The memo in words, the record the user keeps, and the check-back against a later file."""
import hashlib
from datetime import date
from fractions import Fraction

from . import config
from .decide import METRICS, cases_for, score, tally

VERDICTS = {"move": "Move now", "test": "Small test", "wait": "Wait", "skip": "Don't add"}
THINGS = {"orders": ("orders", "delivered", "lost", "in transit"),
          "leads": ("leads", "qualified", "not qualified", "not yet reviewed")}
SIGN = {"INR": "₹", "USD": "$"}


def money(amount, currency):
    """₹1,20,000 for rupees, $120,000 for dollars. Whole units unless there are paise or cents."""
    amount = Fraction(amount)
    cents = round(amount * 100)
    whole, part = divmod(cents, 100)
    digits = f"{whole:,}"
    if currency == "INR" and whole >= 1000:
        head, tail = str(whole)[:-3], str(whole)[-3:]
        groups = []
        while head:
            groups.insert(0, head[-2:])
            head = head[:-2]
        digits = ",".join(groups + [tail])
    return SIGN[currency] + digits + (f".{part:02d}" if part else "")


def shown(metric, value, currency):
    if value is None:
        return "none yet"
    return f"{float(value):.2f}x" if metric == "roas" else money(round(value), currency)


def day(d):
    return f"{d.day} {d:%B %Y}"


def platform(plan, r):
    """The figure the ad platform would show for the same metric, or None if the export can't give it."""
    a = r["ad_set"]
    if plan["metric"] == "roas":
        return None if a.value is None else a.value / a.spend
    return a.spend / a.results if a.results else None


def reason(case, plan, r):
    """Why this ad set got its verdict, in one or two sentences."""
    noun, good, lost, open_ = THINGS[case.kind]
    metric, t, cash = plan["metric"], r["tally"], lambda v: shown(metric, v, case.currency)
    limit = cash(plan["limit"]) if plan["limit"] is not None else None
    n_open, side = len(t["pending"]), ("under" if metric == "roas" else "over")
    res = r["results"]
    if r["why"] == "no_values":
        return "The client's limit is a ROAS, but some orders have no value. Add the order total to the file."
    if r["why"] == "no_match":
        return f"No {noun} in the file say which ad set they came from, so this can't be split by ad set yet."
    if r["why"] == "few_matched":
        return (f"Only {r['found']} {noun} could be tied to this ad set, against the {r['ad_set'].results} Meta reports. "
                "That's too few to judge it.")
    if r["why"] == "none_settled":
        return f"None of its {r['found']} {noun} has settled yet."
    if r["why"] == "best_misses":
        if res["best"] is None:
            return f"Nothing has been {good}."
        return f"Even if every open one is {good}, it reaches {cash(res['best'])}, {side} the client's {limit}."
    if r["why"] == "estimate_misses":
        return (f"At {cash(res['estimate'])} it's {side} the client's {limit}. Its {n_open} {noun} {open_} could still "
                "change that.")
    if r["why"] == "worst_misses":
        return (f"It's inside the client's {limit} at today's rate, but not if the {n_open} {noun} {open_} go badly "
                f"({cash(res['worst'])}).")
    tail = {"double": " That's the most it can take without more than doubling its daily spend.",
            "client": " That's the client's cap."}.get(r["capped_by"], "") if r["cap"] is not None \
        and r["amount"] == int(r["cap"]) else ""
    if r["verdict"] == "test":
        return (f"Only {r['settled']} {noun} have settled, so it gets a small test until it has "
                f"{plan['rules'].min_settled}." + tail)
    passing = f"It stays inside the client's {limit} even at worst case." if limit else "Its worst case is good enough to rank."
    return passing + (tail if r["amount"] else " The budget ran out before its turn.")


def headline(case, plan):
    cash = lambda v: money(v, case.currency)
    moved = [r for r in plan["ranked"] if r["amount"]]
    parts = [f"{cash(r['amount'])} to {r['ad_set'].name}" for r in sorted(moved, key=lambda r: -r["amount"])]
    top = ("Move " + (", ".join(parts[:-1]) + " and " if len(parts) > 1 else "") + parts[-1] + " now.") if parts \
        else "Don't move any of this budget yet."
    if not plan["waits"]:
        return top, "Nothing is left waiting."
    waiting = [r for r in plan["rows"] if r["verdict"] == "wait"]
    why = "Check again then with fresh files." if waiting else "Every ad set that passes is at its cap."
    return top, f"{cash(plan['waits'])} waits until {day(plan['check'])}. {why}"


def assumptions(case, plan):
    noun, good, lost, open_ = THINGS[case.kind]
    rules, window = plan["rules"], plan["window"]
    out = [f"The {case.start:%d %b} to {case.end:%d %b} export covers {case.days} days, and the plan is for "
           f"{plan['days_left']} days.",
           f"Estimate: {noun} {open_} are {lost} at the same rate as the settled ones.",
           f"Worst case: they are {lost} at a rate we'd expect to be exceeded only {100 - config.CONFIDENCE * 100:.0f}% of the "
           "time, given how many have settled. " + (
               f"In your file, {noun} that end up {lost} take longer to settle, so this also checks the ones placed by "
               f"{day(plan['old_enough'])} and uses their rate if it's worse." if plan["old_enough"] else
               f"If {noun} that end up {lost} take longer to settle, the true rate can be higher than this."),
           f"Full funding needs {rules.min_settled} settled {noun}. Smaller ad sets share at most "
           f"{float(config.TEST_SHARE):.0%} of the budget as tests.",
           f"An ad set is judged only when the file accounts for {float(config.MIN_MATCHED):.0%} of the results Meta reports.",
           f"{noun.capitalize()} take {window} days to settle" + {
               "file": ", which covers 9 in 10 of the settled ones in your file.",
               "entered": ", as you entered.", "default": ". That's our default, because the file doesn't show it."}[plan["window_from"]]]
    if rules.no_more_than_double:
        out.append(f"\"Double\" means twice the ad set's average daily spend in the export, for {plan['days_left']} days.")
    if plan["limit"] is None:
        out.append("You chose no limit, so ad sets are only ranked against each other.")
    out.append("This shows which ad set results are recorded against. It doesn't prove the ads caused them.")
    return out


def num(x):
    return None if x is None else str(Fraction(x))


def build(case, plan, files, quotes=None):
    """The record to download. It has no order numbers, names or file text."""
    return {
        "format": "cod-memo-1", "kind": case.kind, "currency": case.currency, "snapshot": str(case.as_of),
        "period": [str(case.start), str(case.end)], "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items() if v},
        "budget": num(plan["budget"]), "days_left": plan["days_left"], "metric": plan["metric"], "limit": num(plan["limit"]),
        "rules": {"no_more_than_double": plan["rules"].no_more_than_double, "min_settled": plan["rules"].min_settled,
                  "quotes": quotes or {}},
        "moved": num(plan["moved"]), "waits": num(plan["waits"]), "check_again": str(plan["check"]),
        "assumptions": assumptions(case, plan),
        "ad_sets": [{
            "key": r["ad_set"].key, "name": r["ad_set"].name, "spend": num(r["ad_set"].spend),
            "meta_results": r["ad_set"].results, "matched": r["found"],
            **{s: len(r["tally"][s]) for s in ("delivered", "lost", "pending")},
            "estimate": num(r["results"]["estimate"]) if r["results"] else None,
            "worst_case": num(r["results"]["worst"]) if r["results"] else None,
            "account_wide_estimate": r["blended"], "cap": num(r["cap"]),
            "verdict": r["verdict"], "why": reason(case, plan, r), "amount": r["amount"],
            "check_again": str(r["check"]) if r["check"] else None} for r in plan["rows"]]}


class RecordProblem(ValueError):
    pass


def read(record):
    """Check a record the user uploads before trusting its shape."""
    try:
        if record["format"] != "cod-memo-1" or record["kind"] not in THINGS or record["metric"] not in METRICS \
                or record["currency"] not in SIGN:
            raise ValueError
        date.fromisoformat(record["snapshot"])
        start, end = (date.fromisoformat(d) for d in record["period"])
        rows = [{"key": str(a["key"]), "name": str(a["name"]), "spend": Fraction(a["spend"]), "amount": int(a["amount"]),
                 "verdict": a["verdict"], "then": Fraction(a["estimate"]) if a["estimate"] else None,
                 "worst": Fraction(a["worst_case"]) if a["worst_case"] else None,
                 "blended": bool(a["account_wide_estimate"])} for a in record["ad_sets"]]
        if any(r["verdict"] not in VERDICTS or r["spend"] <= 0 for r in rows):
            raise ValueError
        limit = Fraction(record["limit"]) if record["limit"] else None
        return {"start": start, "end": end, "rows": rows, "limit": limit, "metric": record["metric"],
                "kind": record["kind"], "currency": record["currency"], "snapshot": date.fromisoformat(record["snapshot"]),
                "waits": Fraction(record["waits"])}
    except (KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError):
        raise RecordProblem("This isn't a memo record from this tool, or it was edited. Upload the JSON file you "
                            "downloaded with the memo.") from None


def check_back(old, case):
    """The same orders, seen later. Spend is the memo's own, so only delivery has changed."""
    if case.kind != old["kind"] or case.currency != old["currency"]:
        raise RecordProblem("The later files are a different kind or currency from the memo's.")
    if case.as_of <= old["snapshot"]:
        raise RecordProblem(f"The memo was made on {old['snapshot']}. Use a later snapshot date.")
    out = []
    for r in old["rows"]:
        t = tally([o for o in case.orders if o.ad_set == r["key"] and old["start"] <= o.placed <= old["end"]])
        counts = {s: len(t[s]) for s in ("delivered", "lost", "pending")}
        now = cases_for(old["metric"], r["spend"], t)[1]["estimate"] if counts["delivered"] + counts["lost"] else None
        limit, met = old["limit"], None
        if limit is not None and now is not None:
            met = now >= limit if old["metric"] == "roas" else now <= limit
        out.append({**r, **counts, "now": now, "met": met,
                    "settled_only": score(old["metric"], r["spend"], counts["delivered"], t["value"]["delivered"])})
    return out
