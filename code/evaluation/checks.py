"""Check one output.csv row against an independent recompute of its case.

check_row() returns a list of {layer, code, detail}. A code starting with "needs_review" is a note
that the tables cannot settle the point. Every other code is a defect.

Shared caps and minimum outcomes are read from the question when it uses the sample data's fixed sentence.
Other prose rules come from the optional `contract` in the case trace:
  secondary_rules      [{metric, operator, limit}]        beyond the request's own limit
  shared_caps          [{ad_ids, cap_usd, effective_on}]  the latest one in force per ad group is used
  min_confirmed_outcomes  number or null
  booking_mode         contains "block" for a whole-block booking
  per_ad_contribution  [{ad_id, value_usd}]               per outcome, before the incentive
  test_terms           {media_per_arm_usd, fees_usd}
A value may be wrapped as {"value": ..., "quote": ...}. Every number must appear in the question or
in a limit note in force at the cutoff, so a wrong contract cannot excuse a wrong plan. Creative
requirements always stay a needs_review note, because a contract cannot prove what an image shows.
"""
import json
import re

from recompute import (JSON_COLUMNS, NO_TERMS, frac, fundable, passes, primary_value, question_terms,
                       shown, solve, worst_case_passes, worth)

CENT = frac("0.01")
STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}
MAX_RATIONALE_WORDS = 60


class UnreadableContract(ValueError):
    pass


def _no_constants(name):
    raise ValueError(f"{name} is not valid JSON")


def _get(item, *names):
    """First present field among `names`, unwrapping {"value": ...}."""
    for name in names:
        value = item.get(name) if isinstance(item, dict) else None
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        if value is not None:
            return value
    return None


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_terms(contract, request, source_text):
    """Turn a trace contract into solver terms. Raises UnreadableContract if it cannot be trusted."""
    known = {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", source_text)}
    words = set(re.findall(r"\bzero\b", source_text, re.I))

    def number(value, what):
        if isinstance(value, str) and re.fullmatch(r"\d+(\.\d+)?", value):
            value = float(value)
        if not is_number(value):
            raise UnreadableContract(f"{what} is not a number")
        if float(value) not in known and not (value == 0 and words):
            raise UnreadableContract(f"{what} {value} is not in the question or a current note")
        return frac(value)

    terms = dict(NO_TERMS)
    minimum = _get(contract, "min_confirmed_outcomes")
    if minimum is not None:
        terms["min_outcomes"] = number(minimum, "minimum outcomes")
    terms["whole_block"] = "block" in str(_get(contract, "booking_mode") or "").lower()
    current = {}
    for cap in contract.get("shared_caps") or []:
        ads = frozenset(_get(cap, "ad_ids", "ads") or [])
        start = str(_get(cap, "effective_on") or "")
        if not ads:
            raise UnreadableContract("shared cap names no ads")
        if start <= request["as_of"] and start >= current.get(ads, ("",))[0]:
            current[ads] = (start, number(_get(cap, "cap_usd", "max_spend_usd", "amount_usd"), "shared cap"))
    terms["shared_caps"] = [(ads, cap) for ads, (_, cap) in current.items()]
    terms["contribution"] = {
        _get(c, "ad_id", "ad_variant_id"): number(_get(c, "value_usd", "contribution_usd"), "contribution")
        for c in contract.get("per_ad_contribution") or []}
    terms["extra_rules"] = [
        (_get(r, "metric", "name"), _get(r, "operator"), number(_get(r, "limit", "limit_pct"), "extra limit"))
        for r in contract.get("secondary_rules") or []
        if _get(r, "metric", "name") != request["secondary_metric"]]
    if any(operator not in ("<=", ">=") for _, operator, _ in terms["extra_rules"]):
        raise UnreadableContract("extra rule has no usable operator")
    return terms


def is_defect(finding):
    return not finding["code"].startswith("needs_review")


def check_row(data, row, contract=None):
    if row.get("case_id") not in data.requests:
        return [{"layer": "evidence", "code": "unknown_case", "detail": str(row.get("case_id"))}]
    return _Checker(data, row, contract).run()


class _Checker:
    def __init__(self, data, row, contract):
        self.data, self.row, self.contract = data, row, contract
        self.case_id = row["case_id"]
        self.request = data.requests[self.case_id]
        self.as_of = self.request["as_of"]
        self.rules = data.text_rules(self.case_id)
        self.pairs = {(c["ad_id"], c["scope_id"]): c for c in data.candidates(self.case_id, False)}
        self.terms, self.found = question_terms(self.request), []

    def add(self, layer, code, detail):
        self.found.append({"layer": layer, "code": code, "detail": detail})

    def review(self, layer, what, detail):
        self.add(layer, f"needs_review:{what}", detail)

    def run(self):
        if not self.shape():
            return self.found
        if self.contract:
            try:
                stated = read_terms(self.contract, self.request, self.data.source_text(self.case_id))
                for name in ("shared_caps", "min_outcomes"):
                    if self.terms[name] and stated[name] != self.terms[name]:
                        self.add("reasoning", "contract_misread", f"{name} in the trace differs from the question")
                        stated[name] = self.terms[name]
                stated["worst_case"] = self.terms["worst_case"]  # always read from the question
                self.terms = stated
            except (UnreadableContract, AttributeError, TypeError) as error:
                self.review("reasoning", "contract", f"contract not usable: {error}")
                self.contract = None
        self.metrics()
        self.comparisons()
        self.creative()
        self.evidence()
        self.rationale()
        if self.allocations():
            self.best_plan()
        return self.found

    # Layer: shape of every cell
    def shape(self):
        self.cells, start = {}, len(self.found)
        for column in JSON_COLUMNS:
            try:
                value = json.loads(self.row.get(column) or "", parse_constant=_no_constants)
                if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
                    raise ValueError("not an array of objects")
                self.cells[column[:-5]] = value
            except ValueError as error:
                self.add("evidence" if column.startswith("evidence") else
                         "decision" if column.startswith("alloc") else "reasoning",
                         "bad_json", f"{column}: {error}")
        for a in self.cells.get("allocations", []):
            if not (isinstance(a.get("ad_variant_id"), str) and self.scope_of(a)
                    and is_number(a.get("allocation_usd"))):
                self.add("decision", "bad_shape", f"allocation {a}")
        for m in self.cells.get("decision_metrics", []):
            if not (isinstance(m.get("ad_variant_id"), str) and self.scope_of(m)
                    and isinstance(m.get("primary"), dict) and isinstance(m.get("secondary"), dict)
                    and all(m[k].get("status") in STATUSES and {"name", "value", "unit"} <= m[k].keys()
                            and (m[k]["value"] is None or is_number(m[k]["value"]))
                            for k in ("primary", "secondary"))
                    and {"operator", "limit", "meets_limit"} <= m["secondary"].keys()):
                self.add("reasoning", "bad_shape", f"metric row for {m.get('ad_variant_id')}")
        for r in self.cells.get("creative_recommendations", []):
            if not (r.get("element") and r.get("proposed_change")) or "ad_variant_id" not in r:
                self.add("reasoning", "bad_shape", f"creative recommendation for {r.get('ad_variant_id')}")
        for e in self.cells.get("evidence_refs", []):
            if not (isinstance(e.get("source_id"), str) and e.get("detail")):
                self.add("evidence", "bad_shape", f"evidence reference {e}")
        return len(self.found) == start

    @staticmethod
    def scope_of(item):
        scope = item.get("scope")
        return scope.get("scope_id") if isinstance(scope, dict) else None

    # Layer: decision
    def allocations(self):
        plan, start = {}, len(self.found)
        for a in self.cells["allocations"]:
            key = (a["ad_variant_id"], self.scope_of(a))
            if key in plan:
                self.add("decision", "duplicate_allocation", f"{key[0]} in {key[1]}")
            plan[key] = plan.get(key, 0) + frac(a["allocation_usd"])
        budget, spent = frac(self.request["budget_usd"]), sum(plan.values())
        try:
            left = frac(self.row["unallocated_budget_usd"])
        except (KeyError, ValueError):
            left = None
        if left is None or abs(spent + left - budget) > CENT:
            self.add("decision", "budget_mismatch",
                     f"${float(spent):g} funded and {self.row.get('unallocated_budget_usd')!r} left of ${float(budget):g}")
        if spent > budget + CENT:
            self.add("decision", "over_budget", f"${float(spent):g} of ${float(budget):g}")
        scope_totals = {}
        for key, amount in plan.items():
            self.one_allocation(key, amount)
            scope_totals[key[1]] = scope_totals.get(key[1], 0) + amount
        for scope_id, total in scope_totals.items():
            scope = self.data.scopes.get(scope_id)
            if scope and scope["max_spend_usd"] is not None and total > frac(scope["max_spend_usd"]) + CENT:
                self.add("decision", "over_scope_cap", f"{scope_id} ${float(total):g} over ${scope['max_spend_usd']:g}")
        for ads, cap in self.terms["shared_caps"]:
            total = sum(v for (ad, _), v in plan.items() if ad in ads)
            if total > cap + CENT:
                self.add("decision", "over_shared_cap", f"{sorted(ads)} ${float(total):g} over ${float(cap):g}")
        if self.terms["whole_block"]:
            prices = {k: self.pairs[k]["ad_cap"] for k in plan if k in self.pairs}
            if len(plan) > 1 or any(abs(plan[k] - (budget if p is None else p)) > CENT for k, p in prices.items()):
                self.add("decision", "not_one_whole_block", "fund at most one block, at its full price")
        self.plan = plan
        return len(self.found) == start

    def one_allocation(self, key, amount):
        (ad, scope_id), label = key, f"{key[0]} in {key[1]}"
        if amount <= 0:
            self.add("decision", "bad_amount", f"{label} gets ${float(amount):g}")
        if ad not in self.data.ads or scope_id not in self.data.scopes:
            return self.add("decision", "unknown_id", label)
        if self.data.ads[ad]["ad_source"] == "peer":
            self.add("decision", "peer_funded", label)
        if self.data.scopes[scope_id]["case_id"] != self.case_id:
            return self.add("decision", "foreign_scope", label)
        c = self.pairs.get(key)
        if not self.data.scopes[scope_id]["eligible"]:
            self.add("decision", "ineligible_scope", label)
        if c is None:
            return self.add("decision", "no_delivery", f"{label} has never run there")
        if c["ad_cap"] is not None and amount > c["ad_cap"] + CENT:
            self.add("decision", "over_ad_limit",
                     f"{label} ${float(amount):g} over ${float(c['ad_cap']):g} ({c['limit']['limit_id']})")
        # The client may allow spending on a bounded worst case. The other rules still apply to it.
        bounded = worst_case_passes(self.data, self.request, c, self.terms)
        if c["outcome_status"] != "confirmed" or (c["rate_status"] != "confirmed" and not bounded):
            self.add("decision", "unsettled_funded",
                     f"{label} outcome {c['outcome_status']}, {self.request['secondary_metric']} {c['rate_status']}")
        elif not c["meets_limit"] and not bounded:
            detail = f"{label} at {float(c['rate']):.2f}% against {self.limit_text()}"
            if "fixed_offers" in self.rules:
                self.review("decision", "fixed_offers", detail + ", the request may use combined projections")
            else:
                self.add("decision", "fails_limit", detail)
        elif not fundable(self.data, self.request, c, self.terms):
            self.add("decision", "not_fundable", f"{label} has {c['outcomes']} outcomes and fails a capacity, "
                                                 "minimum-outcome or extra-rate rule")

    def limit_text(self):
        return f"{self.request['secondary_operator']} {float(self.request['secondary_limit_pct']):g}%"

    def best_plan(self):
        """Compare with the recomputed plan. An equally good plan passes, so ties are safe."""
        open_rules = set(self.rules)
        open_rules -= {name for name, stated in {
            "shared_cap": self.terms["shared_caps"], "whole_block": self.terms["whole_block"],
            "contribution": self.terms["contribution"], "min_outcomes": self.terms["min_outcomes"],
            "extra_rate": self.terms["extra_rules"]}.items() if stated}
        best = solve(self.data, self.case_id, self.terms)
        if best is None:
            return self.review("decision", "value_per_outcome", "no value per outcome in the request")
        same = best == self.plan or self.value(self.plan) >= self.value(best) - CENT
        shown = ", ".join(f"{ad}/{scope} ${float(v):g}" for (ad, scope), v in best.items()) or "nothing"
        if open_rules:
            self.review("decision", "+".join(sorted(open_rules)),
                        f"text rule not checked here, table-only plan {'agrees' if same else 'funds ' + shown}")
        elif not same:
            self.add("decision", "not_best_plan", f"recompute funds {shown}")

    def value(self, plan):
        return sum(worth(self.request, self.pairs[key], amount, self.terms) for key, amount in plan.items())

    # Layer: reasoning
    def metrics(self):
        covered = set()
        for m in self.cells["decision_metrics"]:
            key = (m["ad_variant_id"], self.scope_of(m))
            c, label = self.pairs.get(key), f"{key[0]} in {key[1]}"
            if c is None:
                scope = self.data.scopes.get(key[1])
                if scope and scope["case_id"] is None and (key[1], key[0]) in self.data.pairs:
                    continue  # a peer benchmark row, judged by the comparable-window review
                self.add("reasoning", "unknown_metric_row", label)
                continue
            covered.add(key)
            self.primary(m, c, label)
            self.secondary(m["secondary"], c, label)
        for key, c in self.pairs.items():
            if c["eligible"] and key not in covered:
                self.add("reasoning", "missing_metric_row", f"{key[0]} in {key[1]}")

    def primary(self, m, c, label):
        got, value = m["primary"], primary_value(self.request, c, self.terms)
        status = c["outcome_status"] if c["outcome_status"] != "confirmed" or value is not None else "unavailable"
        raw = self.rules & {"dashboard_count", "contribution", "whole_block", "fixed_offers"}
        pooled = len(c["deliveries"]) > 1

        def wrong(code, detail):
            if raw or pooled or got["status"] in ("projected", "partial_window"):
                self.review("reasoning", code, f"{label} {detail} ({'+'.join(sorted(raw)) or got['status']})")
            else:
                self.add("reasoning", code, f"{label} {detail}")

        if got["name"] != self.request["objective"]:
            return self.review("reasoning", "metric_name", f"{label} reports {got['name']}")
        if got["status"] != status:
            wrong("primary_status", f"says {got['status']}, expected {status}")
        elif not same_number(got["value"], value):
            wrong("primary_value", f"says {got['value']}, expected {shown(value)}")
        for field, expected in (("spend_usd", c["spend"]), ("qualifying_outcomes", c["outcomes"])):
            if field in m and not same_number(m[field], expected):
                wrong(field, f"{field} says {m[field]}, expected {shown(expected)}")

    def secondary(self, got, c, label):
        name, operator, limit = got["name"], self.request["secondary_operator"], frac(self.request["secondary_limit_pct"])
        value, status = c["rate"], c["rate_status"]
        if name != self.request["secondary_metric"]:
            extra = next((r for r in self.terms["extra_rules"] if r[0] == name), None)
            if extra is None:
                return self.review("reasoning", "secondary_name", f"{label} reports {name}")
            value, status, _ = self.data.rate(c["scope_id"], c["ad_id"], name, self.as_of)
            _, operator, limit = extra
        if got["status"] != status:
            self.add("reasoning", "secondary_status", f"{label} says {got['status']}, expected {status}")
        elif not same_number(got["value"], value):
            self.add("reasoning", "secondary_value", f"{label} says {got['value']}, expected {shown(value)}")
        if got["operator"] != operator or not same_number(got["limit"], limit):
            self.add("reasoning", "wrong_limit", f"{label} uses {got['operator']} {got['limit']}")
        expected = None if value is None else passes(value, operator, limit)
        if got["meets_limit"] is not expected:
            self.add("reasoning", "meets_limit", f"{label} says {got['meets_limit']}, expected {expected}")

    def comparisons(self):
        proposed = 0
        for c in self.cells["comparisons"]:
            for field in ("arms", "varied", "held_fixed"):
                if not (isinstance(c.get(field), list) and c[field] and all(isinstance(v, str) for v in c[field])):
                    self.add("reasoning", "bad_comparison", f"{field} must be a non-empty list of strings")
            if c.get("status") == "analyzed":
                self.analyzed(c)
            elif c.get("status") == "proposed":
                proposed += 1
                self.proposed(c)
            else:
                self.add("reasoning", "bad_comparison", f"status {c.get('status')!r}")
        self.conditional_test(proposed)
        reported = {c.get("comparison_id") for c in self.cells["comparisons"]}
        for name in self.data.tests:
            date, owner = self.data.sources[name]
            if owner == self.case_id and date <= self.as_of and name not in reported:
                self.review("reasoning", "unreported_test", f"{name} was complete by the cutoff")
        if not proposed and re.search(r"\b(propose|recommend|design|draft|sketch)\b[^.]*\b(test|comparison)\b(?! for ad_\d+ only)",
                                      self.request["question"], re.I):
            self.review("reasoning", "no_proposed_test", "the request appears to ask for one")

    def analyzed(self, c):
        name = c.get("comparison_id")
        rows = self.data.tests.get(name)
        if not rows:
            return self.add("evidence", "unknown_comparison", str(name))
        date, owner = self.data.sources[name]
        if owner != self.case_id:
            self.add("evidence", "foreign_comparison", f"{name} belongs to {owner}")
        if date > self.as_of:
            self.add("evidence", "late_comparison", f"{name} reported {date}")
        if not c.get("finding"):
            self.add("reasoning", "bad_comparison", f"{name} has no finding")
        arms = {r["arm_id"] for r in rows}
        named = {arm for arm in arms if any(arm in str(a) for a in c.get("arms") or [])}
        if named != arms:
            self.add("reasoning", "wrong_arms", f"{name} must report {sorted(arms)}")
        changed = self.changed_fields(rows)
        if len(changed) > 1 and len(c.get("varied") or []) < 2:
            whole = re.search(r"whole|multiple|several|more than one|not (?:to )?(?:any )?(?:one|a single)", str(c.get("finding")), re.I)
            (self.review if whole else self.add)("reasoning", "single_element_credit",
                        f"{name} arms differ in {', '.join(changed)} but one change is listed")

    def changed_fields(self, rows):
        ads = [self.data.ads[self.data.deliveries[r["delivery_id"]]["ad_id"]] for r in rows]
        return [f for f in ("ad_copy", "cta", "media_path") if len({a[f] for a in ads}) > 1]

    def proposed(self, c):
        if c.get("comparison_id") is not None:
            self.add("reasoning", "bad_proposal", "a proposed test needs a null comparison_id")
        if isinstance(c.get("arms"), list) and len(c["arms"]) != 2:
            self.add("reasoning", "bad_proposal", f"{len(c['arms'])} arms")
        if not c.get("decision_rule"):
            self.add("reasoning", "bad_proposal", "no decision_rule")
        if isinstance(c.get("varied"), list) and len(c["varied"]) > 1:
            self.review("reasoning", "several_changes", f"proposed test varies {len(c['varied'])} things")
        cost, room, fits = (c.get(k) for k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget"))
        if cost is None and room is None and fits is None:
            return
        if not (is_number(cost) and is_number(room) and isinstance(fits, bool)):
            if None in (cost, room, fits):
                return self.review("reasoning", "test_cost", "cost fields are incomplete")
            return self.add("reasoning", "test_cost", "cost fields have the wrong type")
        if fits != (frac(cost) <= frac(room) + CENT):
            self.add("reasoning", "test_cost", f"fits_budget {fits} with ${cost} cost and ${room} available")
        left = self.row.get("unallocated_budget_usd")
        if not same_number(room, frac(left) if re.fullmatch(r"-?\d+(\.\d+)?", left or "") else None):
            self.add("reasoning", "test_cost", f"${room} available but ${left} is left after the rollout")
        terms = (self.contract or {}).get("test_terms") or {}
        arm = _get(terms, "media_per_arm_usd")
        if is_number(arm) and not same_number(cost, 2 * frac(arm) + frac(_get(terms, "fees_usd") or 0)):
            self.add("reasoning", "test_cost", f"${cost} is not two arms at ${arm} plus fees")

    def conditional_test(self, proposed):
        """'Recommend a test for ad_N only if the current cohort has a settled count of zero.'"""
        match = re.search(r"test for (ad_\d+) only if [^.]*settled count of zero", self.request["question"])
        if not match:
            return
        counts = [c for (ad, _), c in self.pairs.items() if ad == match[1] and c["eligible"]]
        zero = {c["outcome_status"] == "confirmed" and c["outcomes"] == 0 for c in counts}
        if len(zero) != 1:
            self.review("reasoning", "conditional_test", f"{match[1]} cohorts disagree on a settled zero")
        elif zero == {True} and not proposed:
            self.add("reasoning", "conditional_test", f"{match[1]} settled at zero, so a test was requested")
        elif zero == {False} and proposed:
            self.add("reasoning", "conditional_test", f"{match[1]} has no settled zero, so no test was requested")

    def creative(self):
        for r in self.cells["creative_recommendations"]:
            ad = r["ad_variant_id"]
            if ad is not None and ad not in self.data.ads:
                self.add("reasoning", "unknown_ad", f"creative recommendation for {ad}")
            elif ad is not None and self.data.ads[ad]["campaign_id"] != self.request["campaign_id"]:
                self.review("reasoning", "creative_base", f"{ad} is not one of this client's ads")

    def rationale(self):
        words = len((self.row.get("rationale") or "").split())
        if not words:
            self.add("decision", "no_rationale", "empty rationale")
        elif words > MAX_RATIONALE_WORDS:
            self.add("decision", "long_rationale", f"{words} words")

    # Layer: evidence
    def evidence(self):
        cited = set()
        for ref in self.cells["evidence_refs"]:
            source = ref["source_id"]
            cited.add(source)
            if source in (self.case_id, self.request["campaign_id"]):
                continue
            if source in self.data.ads:
                ad = self.data.ads[source]
                if ad["ad_source"] == "campaign" and ad["campaign_id"] != self.request["campaign_id"]:
                    self.add("evidence", "foreign_source", f"{source} belongs to {ad['campaign_id']}")
            elif source not in self.data.sources:
                if not any((self.data.folder / p / source).is_file() for p in ("", "campaign_briefs")):
                    self.add("evidence", "unknown_source", source)
            else:
                date, owner = self.data.sources[source]
                if date and date > self.as_of:
                    self.add("evidence", "late_source", f"{source} is dated {date}, cutoff {self.as_of}")
                if owner not in (None, self.case_id):
                    self.add("evidence", "foreign_source", f"{source} belongs to {owner}")
        for a in self.cells["allocations"]:
            c = self.pairs.get((a["ad_variant_id"], self.scope_of(a)))
            needed = [*c["outcome_ids"], *c["rate_ids"]] if c else []
            missing = [s for s in needed if s not in cited]
            if missing:
                self.add("evidence", "uncited_support", f"{c['ad_id']} in {c['scope_id']} lacks {', '.join(missing)}")


def same_number(got, expected):
    """Displayed values may be rounded to two decimals."""
    if got is None or expected is None:
        return got is None and expected is None
    return is_number(got) and abs(frac(got) - expected) <= frac("0.0051")
