"""Turns a Case and the client's rules into verdicts and a split. No model calls and no floats in the money."""
from dataclasses import dataclass, field
from datetime import timedelta
from fractions import Fraction
from functools import lru_cache
from math import ceil, exp, floor, lgamma, log

from agent.solver import passes

from . import config

METRICS = {"roas": "delivered ROAS", "cost_per_order": "cost per delivered order",
           "cost_per_lead": "cost per qualified lead"}


@dataclass
class Rules:
    limit: Fraction | None = None      # None only when the user chose "no limit"
    metric: str | None = None          # a key of METRICS; needed with a limit
    caps: dict = field(default_factory=dict)  # AdSet.key -> most it may take from this budget
    no_more_than_double: bool = False
    min_settled: int = config.MIN_SETTLED


@lru_cache(maxsize=4096)
def worst_loss_rate(lost, delivered, confidence=config.CONFIDENCE):
    """The quantile of Beta(lost + 1, delivered + 1). With whole numbers its CDF is a binomial tail."""
    n, start = lost + delivered + 1, lost + 1
    ways = [lgamma(n + 1) - lgamma(k + 1) - lgamma(n - k + 1) for k in range(start, n + 1)]
    low, high = 0.0, 1.0
    for _ in range(50):
        x = (low + high) / 2
        a, b = log(x), log(1 - x)
        below = sum(exp(w + k * a + (n - k) * b) for k, w in enumerate(ways, start))
        low, high = (x, high) if below < confidence else (low, x)
    return Fraction(high).limit_denominator(10 ** 9)


def pick_metric(case, rules):
    if case.kind == "leads":
        return "cost_per_lead"
    if rules.limit is not None and rules.metric in ("roas", "cost_per_order"):
        return rules.metric
    matched = [o for o in case.orders if o.ad_set]
    return "roas" if all(o.value is not None for o in matched or case.orders) else "cost_per_order"


def score(metric, spend, good, value):
    """ROAS from value, or cost from a count. None when nothing arrived, so there is no cost to show."""
    if metric == "roas":
        return value / spend
    return spend / good if good else None


def better(metric, a, b):
    """Sort key part: lower is better."""
    return -a if metric == "roas" else a


def clears(metric, result, limit):
    if limit is None:
        return True
    return result is not None and passes(result, ">=" if metric == "roas" else "<=", limit)


def tally(orders):
    groups = {s: [o for o in orders if o.status == s] for s in ("delivered", "lost", "pending")}
    return {**groups, "value": {s: sum((o.value or 0 for o in g), Fraction(0)) for s, g in groups.items()}}


def slow_losses(case):
    """Days a loss takes to show, if this file shows losses settling later than good results. Otherwise None.

    When they do, the newest settled orders are mostly the good ones, and their loss rate looks too low.
    """
    days = {s: sorted((o.status_date - o.placed).days for o in case.orders if o.status == s and o.status_date)
            for s in ("lost", "delivered")}
    lost, good = days["lost"], days["delivered"]
    if min(len(lost), len(good)) < config.SETTLE_SAMPLE:
        return None
    if Fraction(sum(lost), len(lost)) <= Fraction(sum(good), len(good)) + config.SLOWER_DAYS:
        return None
    return lost[ceil(0.9 * len(lost)) - 1]


def cases_for(metric, spend, t, old_enough=None):
    """Estimate, worst and best result, with pending orders lost at the settled, cautious and zero rate.

    old_enough: the last order date whose losses have had time to show. The worst case uses those orders' rate if higher.
    """
    good, bad, open_ = (len(t[s]) for s in ("delivered", "lost", "pending"))
    rates = {"estimate": Fraction(bad, good + bad), "worst": worst_loss_rate(bad, good), "best": Fraction(0)}
    if old_enough:
        old_bad, old_good = (sum(o.placed <= old_enough for o in t[s]) for s in ("lost", "delivered"))
        rates["worst"] = max(rates["worst"], worst_loss_rate(old_bad, old_good))
    if not open_:
        rates["worst"] = rates["estimate"]
    return rates, {name: score(metric, spend, good + open_ * (1 - r),
                               t["value"]["delivered"] + t["value"]["pending"] * (1 - r)) for name, r in rates.items()}


def settle_window(case, entered=None):
    days = sorted(case.settle_days)
    if len(days) >= config.SETTLE_SAMPLE:
        return days[ceil(0.9 * len(days)) - 1], "file"
    return (entered, "entered") if entered else (config.SETTLE_DAYS, "default")


def check_date(case, pending, window):
    latest = max((o.placed for o in pending), default=case.as_of)
    return max(latest + timedelta(days=window), case.as_of + timedelta(days=1))


def decide(case, rules, budget, days_left, settle_days=None):
    """One result per ad set plus the split. Amounts are whole rupees or dollars, rounded down."""
    metric, limit = pick_metric(case, rules), rules.limit
    window, window_from = settle_window(case, settle_days)
    slow = slow_losses(case)
    old_enough = case.as_of - timedelta(days=slow) if slow is not None else None
    next_file = case.as_of + timedelta(days=config.NEXT_FILE_DAYS)
    matched = [o for o in case.orders if o.ad_set]
    no_values = metric == "roas" and any(o.value is None for o in matched or case.orders)
    everyone = tally(case.orders)
    rows = []
    for a in case.ad_sets.values():
        t = tally([o for o in matched if o.ad_set == a.key])
        found, settled = sum(len(t[s]) for s in ("delivered", "lost", "pending")), len(t["delivered"]) + len(t["lost"])
        r = {"ad_set": a, "tally": t, "found": found, "settled": settled, "amount": 0, "cap": None, "capped_by": None,
             "daily": a.spend / case.days, "rates": None, "results": None, "blended": False, "check": None}
        rows.append(r)
        if no_values:
            r["verdict"], r["why"], r["check"] = "wait", "no_values", next_file
            continue
        if not matched:  # nothing can be split by ad set, so show the account's loss rate on Meta's own count
            r["verdict"], r["why"], r["check"] = "wait", "no_match", next_file
            if a.results and everyone["delivered"] + everyone["lost"]:
                r["blended"] = True
                r["rates"], whole = cases_for(metric, a.spend, everyone, old_enough)
                average = sum(everyone["value"].values()) / len(case.orders)
                r["results"] = {k: score(metric, a.spend, a.results * (1 - rate), a.results * average * (1 - rate))
                                for k, rate in r["rates"].items()}
            continue
        if found < config.MIN_MATCHED * a.results:
            r["verdict"], r["why"], r["check"] = "wait", "few_matched", next_file
            continue
        if not settled:
            r["verdict"], r["why"] = "wait", "none_settled"
            r["check"] = check_date(case, t["pending"], window)
            continue
        r["rates"], r["results"] = cases_for(metric, a.spend, t, old_enough)
        if not clears(metric, r["results"]["best"], limit) or r["results"]["worst"] is None:
            r["verdict"], r["why"] = "skip", "best_misses"
        elif not clears(metric, r["results"]["worst"], limit):
            r["verdict"], r["check"] = "wait", check_date(case, t["pending"], window)
            r["why"] = "worst_misses" if clears(metric, r["results"]["estimate"], limit) else "estimate_misses"
        elif settled < rules.min_settled:
            r["verdict"], r["why"], r["check"] = "test", "few_settled", check_date(case, t["pending"], window)
        else:
            r["verdict"], r["why"] = "move", "clears"
        caps = []
        if a.key in rules.caps:
            caps.append((rules.caps[a.key], "client"))
        if rules.no_more_than_double:
            caps.append((2 * r["daily"] * days_left, "double"))
        if caps:
            r["cap"], r["capped_by"] = min(caps)

    left = Fraction(budget)
    ranked = sorted((r for r in rows if r["verdict"] in ("test", "move")),
                    key=lambda r: (better(metric, r["results"]["worst"], None), r["ad_set"].name, r["ad_set"].key))
    slice_left = left * config.TEST_SHARE
    for r in (r for r in ranked if r["verdict"] == "test"):
        need = (rules.min_settled - r["settled"]) * r["ad_set"].spend / r["found"]
        r["amount"] = floor(min(x for x in (slice_left, need, r["cap"]) if x is not None))
        slice_left -= r["amount"]
        left -= r["amount"]
    for r in (r for r in ranked if r["verdict"] == "move"):
        r["amount"] = floor(min(x for x in (left, r["cap"]) if x is not None))
        left -= r["amount"]
    waiting = [r["check"] for r in rows if r["check"] and r["verdict"] == "wait"]
    return {"metric": metric, "limit": limit, "rows": rows, "ranked": ranked, "budget": Fraction(budget),
            "moved": Fraction(budget) - left, "waits": left, "window": window, "window_from": window_from,
            "check": min(waiting) if waiting else next_file, "old_enough": old_enough, "days_left": days_left, "rules": rules}
