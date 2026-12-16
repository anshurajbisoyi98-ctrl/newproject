"""Read-only access to the dataset, with the decision cutoff applied in one place."""
import csv
import sqlite3
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

TABLES = ("ads", "case_scopes", "ad_limits", "delivery_report", "outcome_reports",
          "secondary_reports", "ab_tests", "video_segment_metrics")


def _rows(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        table = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone()[0]
        return [dict(r) for r in con.execute(f'SELECT * FROM "{table}"')]
    finally:
        con.close()


def _group(rows, key):
    out = defaultdict(list)
    for r in rows:
        out[r[key]].append(r)
    return out


def latest(rows, as_of):
    """Newest report visible at the cutoff. A pending row is returned as pending, never skipped."""
    seen = [r for r in rows if r["reported_on"] <= as_of]
    return max(seen, key=lambda r: r["reported_on"]) if seen else None


def number(text):
    return None if text in (None, "") else Fraction(str(text))


class Store:
    def __init__(self, dataset_dir):
        self.dir = Path(dataset_dir)
        raw = {t: _rows(self.dir / f"{t}.sqlite") for t in TABLES}
        self.ads = {a["ad_id"]: a for a in raw["ads"]}
        self.scopes = {s["scope_id"]: s for s in raw["case_scopes"]}
        self.deliveries = {d["delivery_id"]: d for d in raw["delivery_report"]}
        self._scopes = _group(raw["case_scopes"], "case_id")
        self._deliveries = _group(raw["delivery_report"], "scope_id")
        self._outcomes = _group(raw["outcome_reports"], "delivery_id")
        self._secondary = _group(raw["secondary_reports"], "delivery_id")
        self._limits = _group(raw["ad_limits"], "scope_id")
        self._ab = _group(raw["ab_tests"], "delivery_id")
        self._ab_by_id = _group(raw["ab_tests"], "comparison_id")
        self._segments = _group(raw["video_segment_metrics"], "delivery_id")
        self.definitions = sorted({o["measurement_definition"] for o in raw["outcome_reports"]
                                   if o["measurement_definition"]})

    def requests(self, name="marketing_requests.csv"):
        with open(self.dir / name, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def brief(self, campaign_id):
        for path in sorted((self.dir / "campaign_briefs").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            if f"`{campaign_id}`" in text:
                return text
        return ""

    def case_scopes(self, case_id):
        return self._scopes.get(case_id, [])

    def scope_deliveries(self, scope_id):
        return self._deliveries.get(scope_id, [])

    def outcomes(self, delivery_id, as_of, event=None):
        return [o for o in self._outcomes.get(delivery_id, [])
                if o["reported_on"] <= as_of and event in (None, o["event"])]

    def secondary(self, delivery_id, as_of, metric=None):
        return [s for s in self._secondary.get(delivery_id, [])
                if s["reported_on"] <= as_of and metric in (None, s["metric"])]

    def current_limit(self, scope_id, ad_id, as_of):
        """The limit in force: already published and already effective, newest first."""
        live = [x for x in self._limits.get(scope_id, []) if x["ad_id"] == ad_id
                and x["reported_on"] <= as_of and x["effective_on"] <= as_of]
        return max(live, key=lambda x: (x["effective_on"], x["reported_on"])) if live else None

    def comparisons(self, delivery_ids, as_of):
        """Completed comparisons touching these deliveries, with every visible arm."""
        ids = {a["comparison_id"] for d in delivery_ids for a in self._ab.get(d, [])
               if a["reported_on"] <= as_of}
        return {i: [a for a in self._ab_by_id[i] if a["reported_on"] <= as_of] for i in sorted(ids)}

    def segments(self, delivery_id, as_of):
        return sorted((s for s in self._segments.get(delivery_id, []) if s["reported_on"] <= as_of),
                      key=lambda s: s["segment_start_ms"])
