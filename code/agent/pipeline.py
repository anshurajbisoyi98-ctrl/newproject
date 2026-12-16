"""Runs one request through every step and records what each step saw and decided."""
import re
import time

from . import creative, dossier, interpret, open_audit, review, verify, write
from .llm import ModelError, Pending
from .solver import solve

EMPTY = {"shared_caps": [], "min_confirmed_outcomes": None, "booking_mode": "divisible",
         "per_ad_contribution": [], "fixed_options": [], "per_market_limit_pct": None,
         "extra_secondary_rules": [], "creative_requirements": [],
         "test_terms": [], "reference_delivery_id": None,
         "wants": dict.fromkeys(("completed_comparison", "proposed_test", "creative_advice",
                                 "peer_benchmark"), False),
         "conditional_instructions": [], "must_answer": [], "suspicious_text": []}


class Agent:
    def __init__(self, store, client):
        self.store, self.client = store, client
        self.definitions = {}
        self.catalog = {}

    def prepare(self, log=print):
        """One-off work shared by all cases: how counts were measured."""
        try:
            self.definitions = creative.classify_definitions(self.client, self.store.definitions)
        except ModelError as e:
            log(f"definition review failed, treating all definitions as usable: {e}")

    def authoritative(self, definition):
        return self.definitions.get(definition, True) if definition else True

    def describe(self, ad_id, steps):
        path = self.store.ads[ad_id]["media_path"]
        if path not in self.catalog:
            try:
                self.catalog[path] = creative.describe(self.store, self.client, ad_id)[0]
            except ModelError as e:
                steps.append({"step": "inspect", "ad_id": ad_id, "error": str(e)[:300]})
                return "description unavailable"
        return self.catalog[path]

    @staticmethod
    def settle_conditions(contract, eligible):
        """Decide 'test only if the settled count is zero' from the records, not by model judgement."""
        results = []
        for item in contract["conditional_instructions"]:
            named = set(re.findall(r"ad_\d+", item["action"]))
            if not named or "zero" not in item["condition"].lower() or "test" not in item["action"].lower():
                continue
            rows = [c for c in eligible if c["ad_id"] in named]
            met = any(c["outcomes"] == 0 and c["outcome_status"] == "confirmed" for c in rows)
            results.append({"condition": item["condition"], "action": item["action"], "met": met,
                            "because": [{"ad_id": c["ad_id"], "count": c["outcomes"],
                                         "status": c["outcome_status"]} for c in rows]})
            contract["wants"]["proposed_test"] = contract["wants"]["creative_advice"] = met
        return results

    def retrieved(self, request, plan, reference):
        """IDs of every record visible at the cutoff that the plan could draw on."""
        ids = {request["case_id"]} | {s["scope_id"] for s in self.store.case_scopes(request["case_id"])}
        deliveries = [d["delivery_id"] for c in plan["candidates"] for d in c["deliveries"]]
        for c in plan["candidates"]:
            ids |= {c["ad_id"]} | ({c["limit"]["limit_id"]} if c["limit"] else set())
            ids |= {r["report_id"] for r in c["outcome_reports"] + c["secondary_reports"]}
        for d in filter(None, [reference]):
            ids |= {d["delivery_id"], d["ad_id"]}
            ids |= {o["report_id"] for o in self.store.outcomes(d["delivery_id"], request["as_of"])}
        for d in deliveries:
            ids |= {d} | {s["segment_report_id"] for s in self.store.segments(d, request["as_of"])}
        return sorted(ids | set(self.store.comparisons(deliveries, request["as_of"])))

    def second_opinion(self, request, contract, plan, facts, text, problems, steps):
        """Another model looks for false statements. A rewrite is kept only if it has fewer of them."""
        case_id = request["case_id"]
        try:
            errors, call = review.review(self.client, facts, request, plan, text, case_id)
        except ModelError as e:
            steps.append({"step": "review", "error": str(e)[:300]})
            return text, problems
        step = {"step": "review", "errors": errors, "rewritten": False, "calls": [call]}
        steps.append(step)
        if not errors:
            return text, problems
        try:
            asks = [f"a reviewer says this is wrong: '{e['statement']}'. {e['why']} Fix it if the input agrees."
                    for e in errors]
            fixed, call = write.write(self.client, facts, case_id, asks, text)
            step["calls"].append(call)
            verify.prune(contract, facts, fixed)
            after = verify.check(self.store, request, contract, facts, fixed)
            left, call = review.review(self.client, facts, request, plan, fixed, case_id, "review_again")
            step["calls"].append(call)
            step |= {"errors_after": left, "problems_after": after}
            if len(after) <= len(problems) and len(left) < len(errors):
                step["rewritten"] = True
                return fixed, after
        except ModelError as e:
            step["error"] = str(e)[:300]
        return text, problems

    def run(self, request):
        started, steps, degraded = time.time(), [], []
        as_of = request["as_of"]
        try:
            read = interpret.interpret(self.store, self.client, request)
            contract, notes = read["contract"], read["notes"]
            steps.append({"step": "interpret", "contract": contract, "repaired": read["repaired"],
                          "problems": read["problems"], "calls": read["calls"]})
            contract["wants"]["creative_advice"] |= contract["wants"]["proposed_test"]
            if read["problems"]:
                degraded.append("contract has unresolved checks")
        except ModelError as e:
            contract, notes = EMPTY, interpret.sources(self.store, request)
            degraded.append("interpreter unavailable")
            steps.append({"step": "interpret", "error": str(e)[:300]})

        draft = solve(self.store, request, contract, authoritative=self.authoritative)
        eligible = [c for c in draft["candidates"] if c["eligible"]]
        if self.store.comparisons([d["delivery_id"] for c in eligible for d in c["deliveries"]], as_of):
            contract["wants"]["completed_comparison"] = True  # a finished test on record is always reported
        conditions = self.settle_conditions(contract, eligible)
        audit = None
        try:
            audit, detail = open_audit.read(self.store, self.client, request, eligible)
            if detail:
                steps.append({"step": "open_audit", "bound": dossier.audit_view(audit), **detail})
        except ModelError as e:
            degraded.append("open audit unavailable")
            steps.append({"step": "open_audit", "error": str(e)[:300]})
        # A $0 cap already blocks its ad. The reason on that note explains the block and isn't a rule to meet.
        blocked = {c["limit"]["limit_id"] for c in eligible if c["limit"] and c["limit"]["max_spend_usd"] == 0}
        contract["creative_requirements"] = [r for r in contract["creative_requirements"]
                                             if r["source_id"] not in blocked]
        for rule in contract["creative_requirements"]:  # a rule that names no ad covers every ad in play
            rule["ad_ids"] = rule["ad_ids"] or sorted({c["ad_id"] for c in eligible})
        need = {a for r in contract["creative_requirements"] for a in r["ad_ids"]}
        if any(contract["wants"].values()):
            need |= {c["ad_id"] for c in eligible}
        reference = self.store.deliveries.get(contract["reference_delivery_id"] or "")
        if reference:
            need.add(reference["ad_id"])
        groups = {}
        for c in eligible:
            groups.setdefault(c["ad_id"], []).extend(c["deliveries"])
        views, waiting = {}, None
        for a in sorted(need):
            try:
                views[a] = creative.ad_view(self.store, a, self.describe(a, steps), as_of,
                                            groups.get(a, []))
            except Pending as e:
                waiting = e
        if waiting:
            raise waiting
        fit = {}
        if contract["creative_requirements"]:
            try:
                fit, verdicts, calls = creative.check_requirements(
                    self.store, self.client, request, contract, views, groups, notes)
                steps.append({"step": "requirements", "verdicts": verdicts, "calls": calls})
            except ModelError as e:
                fit = dict.fromkeys(need, "unclear")
                degraded.append("requirement check unavailable")
                steps.append({"step": "requirements", "error": str(e)[:300]})

        plan = solve(self.store, request, contract, fit, self.authoritative, audit)
        steps.append({"step": "solve", "ranked": plan["ranked"], "allocations": plan["allocations"],
                      "unallocated": plan["unallocated"], "primary_tie": plan["primary_tie"],
                      "reasons": [{"ad_id": c["ad_id"], "scope_id": c["scope_id"],
                                   "reason": c["reason"], "bound_by": c.get("bound_by")}
                                  for c in plan["candidates"]]})
        steps.append({"step": "retrieve", "cutoff": as_of, "source_ids": self.retrieved(request, plan, reference)})
        facts = dossier.build(self.store, request, contract, plan, views, notes, self.authoritative)
        if conditions:
            facts["condition_results"] = conditions
        if audit:
            facts["open_audit"] = dossier.audit_view(audit)
        try:
            text, call = write.write(self.client, facts, request["case_id"])
            removed = verify.prune(contract, facts, text)
            problems, calls = verify.check(self.store, request, contract, facts, text), [call]
            rough = verify.style(facts, text)
            first = problems + rough
            if first:
                fixed, call = write.write(self.client, facts, request["case_id"], first, text)
                calls.append(call)
                removed += verify.prune(contract, facts, fixed)
                after = verify.check(self.store, request, contract, facts, fixed)
                rough_after = verify.style(facts, fixed)
                if (len(after), len(rough_after)) <= (len(problems), len(rough)):
                    text, problems, rough = fixed, after, rough_after  # facts first, then wording
            steps.append({"step": "write", "first_problems": first,
                          "removed": removed, "problems": problems, "wording": rough, "calls": calls})
            text, problems = self.second_opinion(request, contract, plan, facts, text, problems, steps)
            if problems:
                degraded.append("answer has unresolved checks")
        except ModelError as e:
            text = write.plain_text(request, plan, facts)
            degraded.append("writer unavailable")
            steps.append({"step": "write", "error": str(e)[:300]})
        row = write.assemble(self.store, request, contract, plan, facts, text)
        return row, {"case_id": request["case_id"], "steps": steps, "degraded": degraded,
                     "seconds": round(time.time() - started, 2)}
