"""Write website/demo-data.js: the sample orders and the engine's own figures for them, so the site can't drift.

    python3 code/make_website_demo.py
"""
import json
from datetime import date
from pathlib import Path

from memo.decide import Rules, decide
from memo.importer import load_case

ROOT = Path(__file__).resolve().parents[1]


def sample(courier="courier", as_of=date(2026, 10, 30)):
    files = {"meta": "meta", "orders": "orders", "courier": courier}
    return load_case({k: (ROOT / f"samples/cod/{v}.csv").read_bytes() for k, v in files.items()}, as_of)


def main():
    now, later = sample(), sample("courier_a_week_later", date(2026, 11, 6))
    plan, after = decide(now, Rules(), 60000, 7), decide(later, Rules(), 60000, 7)
    out = []
    for r, end in zip(plan["rows"], after["rows"]):
        a, mark = r["ad_set"], {"delivered": "d", "lost": "r", "pending": "t"}
        line = lambda case: "".join(mark[o.status] for o in case.orders if o.ad_set == a.key)
        out.append({"name": a.name, "spend": int(a.spend), "daily": float(r["daily"]), "orders": a.results,
                    "meta": float(a.value / a.spend), **{k: float(v) for k, v in r["results"].items()},
                    "open": len(r["tally"]["pending"]), "now": line(now), "later": line(later),
                    "final": float(end["results"]["estimate"])})
    data = {"adSets": out, "recheck": "4 November 2026", "nextFile": "6 November 2026"}
    assert str(decide(now, Rules(2, "roas"), 60000, 7)["check"]) == "2026-11-04"
    text = "// Written by code/make_website_demo.py from the sample files. Don't edit by hand.\nconst DEMO = "
    (ROOT / "website/demo-data.js").write_text(text + json.dumps(data, indent=1) + ";\n", encoding="utf-8")


if __name__ == "__main__":
    main()
