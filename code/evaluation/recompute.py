"""Recompute each case from the raw files. Shares no code with the agent."""
import csv
import re
import sqlite3
from collections import defaultdict
from fractions import Fraction
from math import floor
from pathlib import Path

DATASET = Path(__file__).resolve().parents[2] / "dataset"
JSON_COLUMNS = ["allocations_json", "decision_metrics_json", "creative_recommendations_json",
                "comparisons_json", "evidence_refs_json"]
COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", *JSON_COLUMNS[1:], "rationale"]

# Counts that help explain demand but are not the signed or final result.
NOT_AUTHORITATIVE = re.compile(r"operational dashboard|dashboard (export|placeholder)|planning deck", re.I)

# Limit notes that only explain an amount. Any other note may carry a rule someone has to read.
PLAIN_NOTE = re.compile(
    r"(placement approval for this variant and segment|current signed spend clearance for this placement"
    r"|current approved ceiling for this delivery line|approved local backup capacity"
    r"|updated operations approval for [^.]*\. availability is local and cannot be transferred"
    r"|signed placement clearance for the current rollout"
    r"|[^.]*(supports? only|can support|cleared up to) \$[\d.]+ of additional spend[^.]*)\.?$", re.I)

QUESTION_RULES = {
    "shared_cap": r"shared cap|joint cap",
    "whole_block": r"(\$\d+|media|activation|complete|whole) block|no partial|full-budget alternative"
                   r"|which full placement|signed reservations|indivisible",
    "fixed_offers": r"fixed booking options|signed media plan",
    "contribution": r"signed (per-order |basket )?contribution",
    "min_outcomes": r"at least \d+ (confirmed|qualifying|settled)",
    "extra_rate": r"both safety checks|zero live-mode|must be at least \d+%",
    "creative": r"approval requires|artwork|sign-off|signed (placement|handoff)|clearance|"
                r"(placement|inventory|stock|terms) note|eligible for that slot|which version is bookable|approved cue",
}


def read_csv(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def frac(value):
    return None if value in (None, "") else Fraction(str(value))


def passes(rate, operator, limit):
    return rate <= limit if operator == "<=" else rate >= limit


class Dataset:
    """All tables in memory, indexed the way the checks need them."""

    def __init__(self, folder=DATASET):
        self.folder = Path(folder)
        self.requests = {r["case_id"]: r for r in read_csv(self.folder / "marketing_requests.csv")}
        self.scopes = {r["scope_id"]: r for r in self._table("case_scopes")}
        self.ads = {r["ad_id"]: r for r in self._table("ads")}
        self.deliveries = {r["delivery_id"]: r for r in self._table("delivery_report")}
        self.outcomes, self.secondary = defaultdict(list), defaultdict(list)
        self.limits, self.pairs = defaultdict(list), defaultdict(list)
        self.case_scopes, self.tests = defaultdict(list), defaultdict(list)
        # source_id -> (date, case_id or None for peers and shared records)
        self.sources = {}
        for s in self.scopes.values():
            self.case_scopes[s["case_id"]].append(s["scope_id"])
            self.sources[s["scope_id"]] = (None, s["case_id"])
        for d in self.deliveries.values():
            self.pairs[d["scope_id"], d["ad_id"]].append(d)
            self.sources[d["delivery_id"]] = (d["delivery_date"], self.case_of(d["delivery_id"]))
        for table, index, key in (("outcome_reports", self.outcomes, "report_id"),
                                  ("secondary_reports", self.secondary, "report_id"),
                                  ("video_segment_metrics", None, "segment_report_id")):
            for r in self._table(table):
                if index is not None:
                    index[r["delivery_id"]].append(r)
                self.sources[r[key]] = (r["reported_on"], self.case_of(r["delivery_id"]))
        for r in self._table("ad_limits"):
            self.limits[r["scope_id"], r["ad_id"]].append(r)
            self.sources[r["limit_id"]] = (r["reported_on"], self.scopes[r["scope_id"]]["case_id"])
        for r in self._table("ab_tests"):
            self.tests[r["comparison_id"]].append(r)
            self.sources[r["comparison_id"]] = (r["reported_on"], self.case_of(r["delivery_id"]))

    def _table(self, name):
        uri = (self.folder / f"{name}.sqlite").resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True)
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(f"SELECT * FROM {name}")]
        finally:
            db.close()

    def case_of(self, delivery_id):
        return self.scopes[self.deliveries[delivery_id]["scope_id"]]["case_id"]

    def current_limit(self, scope_id, ad_id, as_of):
        rows = [r for r in self.limits[scope_id, ad_id]
                if r["effective_on"] <= as_of and r["reported_on"] <= as_of]
        return max(rows, key=lambda r: (r["effective_on"], r["reported_on"]), default=None)

    def rate(self, scope_id, ad_id, metric, as_of):
        """Exact percent rate at the cutoff, pooled over deliveries. Returns (value, status, report ids)."""
        latest = [self._latest(self.secondary[d["delivery_id"]], "metric", metric, as_of)
                  for d in self.pairs[scope_id, ad_id]]
        ids = [r["report_id"] for r in latest if r]
        if any(r and r["numerator"] is None for r in latest):
            return None, "pending", ids
        if None in latest or not sum(r["denominator"] for r in latest):
            return None, "unavailable", ids
        value = Fraction(100 * sum(r["numerator"] for r in latest), sum(r["denominator"] for r in latest))
        return value, "confirmed", ids

    @staticmethod
    def _latest(rows, field, name, as_of):
        rows = [r for r in rows if r[field] == name and r["reported_on"] <= as_of]
        return max(rows, key=lambda r: r["reported_on"], default=None)

    def candidate(self, request, scope_id, ad_id):
        """One ad in one scope: spend, outcomes, rates, limits, as known at the cutoff."""
        as_of, event = request["as_of"], request["success_event"]
        rows, dashboards = [], []
        for d in self.pairs[scope_id, ad_id]:
            reports = [r for r in self.outcomes[d["delivery_id"]] if r["stage"] == "outcome"]
            signed = [r for r in reports if not NOT_AUTHORITATIVE.search(r["measurement_definition"] or "")]
            rows.append(self._latest(signed, "event", event, as_of))
            newest = self._latest(reports, "event", event, as_of)
            if newest is not rows[-1]:
                dashboards.append(newest)
        status = ("pending" if any(r and r["count"] is None for r in rows)
                  else "unavailable" if None in rows else "confirmed")
        count = sum(r["count"] for r in rows) if status == "confirmed" else None
        value, rate_status, rate_ids = self.rate(scope_id, ad_id, request["secondary_metric"], as_of)
        ok = None if value is None else passes(value, request["secondary_operator"],
                                               frac(request["secondary_limit_pct"]))
        scope, limit = self.scopes[scope_id], self.current_limit(scope_id, ad_id, as_of)
        return {"ad_id": ad_id, "scope_id": scope_id, "eligible": scope["eligible"] == 1,
                "spend": sum(frac(d["spend_usd"]) for d in self.pairs[scope_id, ad_id]),
                "deliveries": [d["delivery_id"] for d in self.pairs[scope_id, ad_id]],
                "outcomes": count, "outcome_status": status, "dashboards": dashboards,
                "outcome_ids": [r["report_id"] for r in rows if r],
                "rate": value, "rate_status": rate_status, "rate_ids": rate_ids, "meets_limit": ok,
                "scope_cap": frac(scope["max_spend_usd"]), "limit": limit,
                "ad_cap": frac(limit["max_spend_usd"]) if limit else None}

    def candidates(self, case_id, eligible_only=True):
        request = self.requests[case_id]
        found = [self.candidate(request, scope, ad) for scope, ad in sorted(self.pairs)
                 if self.scopes[scope]["case_id"] == case_id]
        return [c for c in found if c["eligible"] or not eligible_only]

    def text_rules(self, case_id):
        """Names of rules that live only in prose, so the tables alone cannot settle them."""
        request = self.requests[case_id]
        found = {name for name, pattern in QUESTION_RULES.items()
                 if re.search(pattern, request["question"], re.I)}
        for c in self.candidates(case_id):
            note = c["limit"]["reason"] if c["limit"] else ""
            if re.search(r"indivisible|full \$[\d.]+ booking|full block", note, re.I):
                found.add("whole_block")
            elif note and c["ad_cap"] and not PLAIN_NOTE.match(note.strip()):
                found.add("limit_note")
            if re.search(r"contribution is", note, re.I):
                found.add("contribution")
            if c["dashboards"]:
                found.add("dashboard_count")
        if request["objective"] != "net_value":
            found.discard("contribution")
        return found

    def source_text(self, case_id):
        """Question plus limit notes in force at the cutoff: where a text rule may legitimately come from."""
        notes = [c["limit"]["reason"] for c in self.candidates(case_id, False) if c["limit"]]
        return " ".join([self.requests[case_id]["question"], *notes])


NO_TERMS = {"shared_caps": [], "min_outcomes": None, "whole_block": False,
            "contribution": {}, "extra_rules": [], "approved_ads": None, "worst_case": None}


def question_terms(request):
    """Shared caps and minimum outcomes when the question states them in a fixed, parseable sentence."""
    text, terms = request["question"], dict(NO_TERMS)
    minimum = re.search(r"require at least (\d+) confirmed outcomes", text, re.I)
    if minimum:
        terms["min_outcomes"] = int(minimum[1])
    group = re.search(r"shared cap covers (.+?) together", text, re.I)
    versions = re.findall(r"shared cap published and effective on (\d{4}-\d\d-\d\d) (?:was|is) \$([\d.]+\d)", text, re.I)
    current = max((v for v in versions if v[0] <= request["as_of"]), default=None)
    if group and current:
        terms["shared_caps"] = [(frozenset(re.findall(r"ad_\d+", group[1])), frac(current[1]))]
    size = re.search(r"fixed (\d+)-\w+ cohort", text, re.I)
    bad = re.search(r"records (\d+) \w+ among the (\d+) adjudicated", text, re.I)
    if size and bad and re.search(r"worst-case rate to be at or below [^.]* before spending", text, re.I):
        cohort = int(size[1])  # every item not yet adjudicated could still turn out bad
        terms["worst_case"] = (cohort, Fraction(100 * (cohort - int(bad[2]) + int(bad[1])), cohort))
    return terms


def worst_case_passes(data, request, c, terms):
    """An open rate may still be spent on when the client accepts a worst case that is inside the limit."""
    if c["rate_status"] != "pending" or not terms["worst_case"]:
        return False
    cohort, worst = terms["worst_case"]
    sizes = [r["denominator"] for d in c["deliveries"] for r in data.secondary[d] if r["report_id"] in c["rate_ids"]]
    return sizes == [cohort] and passes(worst, request["secondary_operator"], frac(request["secondary_limit_pct"]))


def unit_value(request, ad_id, terms):
    """Net worth of one outcome for net_value requests, otherwise None."""
    if request["objective"] != "net_value":
        return None
    gross = terms["contribution"].get(ad_id, frac(request["outcome_value_usd"]))
    return None if gross is None else gross - (frac(request["incentive_cost_usd"]) or 0)


def primary_value(request, c, terms=NO_TERMS):
    """The request's objective for one candidate, or None when it cannot be computed."""
    if c["outcomes"] is None:
        return None
    if request["objective"] == "cost_per_outcome":
        return c["spend"] / c["outcomes"] if c["outcomes"] else None
    if request["objective"] == "max_confirmed_outcomes":
        return Fraction(c["outcomes"])
    unit = unit_value(request, c["ad_id"], terms)
    return None if unit is None else unit * c["outcomes"] - c["spend"]


def fundable(data, request, c, terms=NO_TERMS):
    """Settled, inside every limit, and allowed by the text rules we were given."""
    if not (c["eligible"] and c["outcomes"]
            and (c["meets_limit"] or worst_case_passes(data, request, c, terms))):
        return False
    if c["limit"] and c["limit"]["remaining_capacity"] == 0:
        return False
    if terms["min_outcomes"] and c["outcomes"] < terms["min_outcomes"]:
        return False
    if terms["approved_ads"] is not None and c["ad_id"] not in terms["approved_ads"]:
        return False
    for metric, operator, limit in terms["extra_rules"]:
        value = data.rate(c["scope_id"], c["ad_id"], metric, request["as_of"])[0]
        if value is None or not passes(value, operator, limit):
            return False
    return True


def worth(request, c, amount, terms=NO_TERMS):
    """Projected objective for `amount` dollars at the historical rate (higher is better)."""
    count = amount * c["outcomes"] / c["spend"]
    if terms["whole_block"]:
        count = floor(count)
    if request["objective"] != "net_value":
        return Fraction(count)
    unit = unit_value(request, c["ad_id"], terms)
    return None if unit is None else unit * count - amount


def solve(data, case_id, terms=NO_TERMS):
    """Best plan under the decision rules: {(ad_id, scope_id): dollars}."""
    request = data.requests[case_id]
    budget = frac(request["budget_usd"])
    options = [c for c in data.candidates(case_id) if fundable(data, request, c, terms)]
    if any(worth(request, c, Fraction(1), terms) is None for c in options):
        return None
    if terms["whole_block"]:
        best, plan = 0, {}
        for c in options:
            price = c["ad_cap"] if c["ad_cap"] is not None else budget
            room = min(budget, price if c["scope_cap"] is None else c["scope_cap"])
            if 0 < price <= room and worth(request, c, price, terms) > best:
                best, plan = worth(request, c, price, terms), {(c["ad_id"], c["scope_id"]): price}
        return plan
    options.sort(key=lambda c: (-worth(request, c, Fraction(1), terms), c["rate"] or 0, c["ad_id"], c["scope_id"]))
    if request["objective"] == "net_value":
        options = [c for c in options if worth(request, c, Fraction(1), terms) > 0]
    plan = {}
    for c in options:
        room = [budget - sum(plan.values())]
        if c["scope_cap"] is not None:
            room.append(c["scope_cap"] - sum(v for (_, s), v in plan.items() if s == c["scope_id"]))
        if c["ad_cap"] is not None:
            room.append(c["ad_cap"])
        if c["limit"] and c["limit"]["remaining_capacity"] is not None:
            room.append(c["limit"]["remaining_capacity"] * c["spend"] / c["outcomes"])
        for ads, cap in terms["shared_caps"]:
            if c["ad_id"] in ads:
                room.append(cap - sum(v for (a, _), v in plan.items() if a in ads))
        if min(room) > 0:
            plan[c["ad_id"], c["scope_id"]] = min(room)
    return plan


def shown(value):
    return None if value is None else round(float(value), 2)
