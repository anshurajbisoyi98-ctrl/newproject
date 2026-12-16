"""Write the sample dataset. Every brand, ad and figure in it is invented.

    python3 code/make_sample_data.py            # writes dataset/

Each request has the traps a buyer meets in practice: a cheap ad that breaks the client's limit, a rate
that is still open, a placement the client can't use, and a report that arrives after the decision date.
"""
import argparse
import csv
import shutil
import sqlite3
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
AS_OF, RAN, REPORTED, LATE = "2026-11-20", "2026-11-02", "2026-11-12", "2026-11-25"

COLUMNS = {
    "ads": "ad_id campaign_id ad_copy cta media_path ad_source brand",
    "case_scopes": "scope_id case_id country region audience platform channel device os language age_band "
                   "eligible max_spend_usd",
    "delivery_report": "delivery_id scope_id delivery_date impressions clicks interactions video_starts "
                       "spend_usd ad_id",
    "outcome_reports": "report_id delivery_id event stage count reported_on settles_on measurement_definition",
    "secondary_reports": "report_id delivery_id metric numerator denominator window_days reported_on settles_on",
    "ad_limits": "limit_id scope_id ad_id max_spend_usd remaining_capacity effective_on reported_on reason",
    "ab_tests": "comparison_id arm_id delivery_id assignment_method changed_element held_fixed reported_on",
    "video_segment_metrics": "segment_report_id delivery_id segment_start_ms segment_end_ms playbacks_at_start "
                             "playbacks_at_end cta_clicks reported_on",
}

# brand, what it sells, result to count, metric to protect, then three ads: (headline, copy, button, colour)
CAMPAIGNS = [
    ("Fernwick Tea", "loose-leaf tea boxes", "kept_order", "return_rate", [
        ("First box, your pick", "Choose any three teas for your first Fernwick box. Skip or stop whenever you like.", "Build a box", "#2f5d50"),
        ("Tea for slow mornings", "A calm cup before the day starts. Fernwick blends are packed the week they ship.", "Shop teas", "#b5743b"),
        ("Half price today", "Half off your first Fernwick box if you order today.", "Claim offer", "#8c2f39")]),
    ("Pedalhaus", "city bike repairs", "completed_repair", "no_show_rate", [
        ("Fixed by Friday", "Book a Pedalhaus repair by Wednesday and ride home on Friday.", "Book a repair", "#1f4e79"),
        ("We come to you", "A Pedalhaus mechanic can fix your bike outside your office.", "See times", "#4b7f52"),
        ("Free safety check", "Bring any bike in for a free safety check this month.", "Get a slot", "#a3582a")]),
    ("Ledgerly", "bookkeeping software", "activated_account", "cancellation_rate", [
        ("Invoices in two clicks", "Send an invoice and match the payment without leaving Ledgerly.", "Start free", "#3b3f8f"),
        ("Close the month faster", "Ledgerly sorts your receipts so month-end takes an afternoon.", "See how", "#22726b"),
        ("Three months free", "Try every Ledgerly feature free for three months.", "Try it free", "#7a3b69")]),
]
PEER = ("Oldbarn Coffee", "Fresh beans at your door every second Tuesday.", "Subscribe")

# Each request: campaign, budget, objective, limit %, caps for the two usable markets, question, and results.
# A result is (ad 1-3, market, spend, count, bad, reviewed). Market "C" can't be used; bad None is still open.
STANDARD = [(1, "A", 80, 20, 1, 20), (2, "A", 80, 10, 0, 10), (3, "A", 80, 32, 8, 32),
            (2, "B", 75, 12, 1, 12), (1, "B", 60, 12, None, 12), (1, "C", 60, 20, 1, 20)]


def scaled(factor):
    """The standard results with every spend changed, so requests differ but keep the same shape."""
    return [(ad, market, spend * factor, *rest) for ad, market, spend, *rest in STANDARD]


REQUESTS = [
    dict(campaign=0, budget=150, limit=10, caps=(100, None), results=STANDARD,
         question="We have $150 left for Fernwick Tea. Where should it go, and why not the half-price ad?"),
    dict(campaign=1, budget=120, limit=10, caps=(None, None), results=scaled(1.5),
         question="Pedalhaus has $120 for next week. Which repair ad should run, and in which city?"),
    dict(campaign=2, budget=200, limit=9, caps=(120, 90), results=scaled(2),
         question="Split the last $200 for Ledgerly. Tell us what you would hold back if anything."),
    dict(campaign=0, budget=90, limit=12, caps=(60, 40), results=scaled(0.8),
         question="Fernwick wants more kept orders from $90. Suggest one change to the winning ad that we could test next."),
    dict(campaign=1, budget=80, limit=10, caps=(None, 50), results=scaled(1.2),
         question="Which Pedalhaus ad gets the remaining $80?"),
    dict(campaign=2, budget=160, limit=10, caps=(110, None), results=scaled(1.1), objective="net_value", value=15,
         question="Put $160 where Ledgerly earns the most after ad cost. An activated account is worth $15 to us."),
    dict(campaign=0, budget=140, limit=10, caps=(90, None), results=scaled(0.9),
         question="Where should Fernwick's last $140 go this month?"),
    dict(campaign=1, budget=100, limit=10, caps=(70, None), results=scaled(1.4),
         question="Pedalhaus can spend $100 more. Which ads and cities have earned it?"),
    dict(campaign=2, budget=110, limit=4, caps=(None, None), results=scaled(1.3),
         question="Ledgerly tightened its cancellation limit to 4%. Is there still a safe place for $110?"),
    dict(campaign=0, budget=130, limit=10, caps=(None, None), split=True, results=scaled(1.6),
         question="Fernwick's top ad ran twice in the same city. Use both runs and place $130."),
    # Rules that exist only in sentences.
    dict(campaign=1, budget=150, limit=10, caps=(100, None), results=STANDARD, ads_cap=True,
         question="Place $150 for Pedalhaus. The shared cap covers {ad1} and {ad2} together. "
                  "The shared cap published and effective on 2026-11-18 is $90."),
    dict(campaign=0, budget=60, limit=2, caps=(None, None), test=True,
         results=[(1, "A", 112, 14, 0, 50), (2, "A", 112, 28, None, 50)],
         question="Can {ad2} take the $60? Its returns review covers a fixed 50-order cohort. It records 0 returns "
                  "among the 49 adjudicated orders, and one is unresolved. That order can add at most one return. "
                  "You may spend today, but we need the worst-case rate to be at or below 2% before spending. "
                  "Also tell us what the finished test showed."),
]
MARKETS = {"A": ("GB", "Leeds", 1), "B": ("GB", "Bristol", 1), "C": ("IE", "Cork", 0)}


def card(path, brand, headline, colour):
    image = Image.new("RGB", (640, 640), colour)
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, 600, 600), outline="white", width=3)
    draw.text((70, 250), headline, fill="white", font_size=48)
    draw.text((70, 530), brand, fill="white", font_size=30)
    image.save(path)


def build(out):
    tables, serial = {name: [] for name in COLUMNS}, {}

    def new(prefix):
        serial[prefix] = serial.get(prefix, 0) + 1
        return f"{prefix}_{serial[prefix]:02d}"

    (out / "media").mkdir(parents=True)
    (out / "campaign_briefs").mkdir()
    ads = {}
    for n, (brand, product, event, metric, creatives) in enumerate(CAMPAIGNS):
        for i, (headline, copy, cta, colour) in enumerate(creatives, 1):
            ads[n, i] = new("ad")
            media = f"media/{ads[n, i]}.png"
            card(out / media, brand, headline, colour)
            tables["ads"].append((ads[n, i], f"campaign_{n + 1:02d}", copy, cta, media, "campaign", brand))
        (out / "campaign_briefs" / f"{brand.lower().replace(' ', '-')}.md").write_text(
            f"# {brand}\n\nCampaign: `campaign_{n + 1:02d}`\n\n{brand} sells {product}. It pays for each "
            f"{event.replace('_', ' ')} and protects its {metric.replace('_', ' ')}.\n", encoding="utf-8")
    tables["ads"].append((new("ad"), "campaign_01", PEER[1], PEER[2], "", "peer", PEER[0]))

    requests = []
    for q in REQUESTS:
        case, n = new("case"), q["campaign"]
        _, _, event, metric, _ = CAMPAIGNS[n]
        scopes = {}
        for market, (country, region, eligible) in MARKETS.items():
            scopes[market] = new("scope")
            cap = dict(zip("AB", q["caps"])).get(market)
            tables["case_scopes"].append((scopes[market], case, country, region, "adults new to the brand",
                                          "Facebook", "facebook_feed", "mobile", "all", "en-GB", "25-54", eligible, cap))
        first = {}
        for ad, market, spend, count, bad, reviewed in q["results"]:
            runs = [(spend, count, bad, reviewed)]
            if q.get("split") and (ad, market) == (1, "A"):  # same totals, reported as two runs
                runs = [(spend / 2, count - 8, 0, reviewed - 8), (spend / 2, 8, bad, 8)]
            for cost, won, wrong, checked in runs:
                d = new("delivery")
                first.setdefault((ad, market), d)
                tables["delivery_report"].append((d, scopes[market], RAN, won * 320, won * 9, won * 11, None,
                                                  round(cost, 2), ads[n, ad]))
                tables["outcome_reports"].append((new("outcome-report"), d, event, "outcome", won, REPORTED, None, None))
                tables["secondary_reports"].append((new("secondary-report"), d, metric, wrong, checked, 14, REPORTED,
                                                    LATE if wrong is None else None))
        late = first[2, "A"]  # arrives after the decision date, so it must be ignored
        tables["outcome_reports"].append((new("outcome-report"), late, event, "outcome", 60, LATE, None, None))
        if q.get("test"):
            name = new("ab-test")
            for arm, ad in (("arm_01", 1), ("arm_02", 2)):
                tables["ab_tests"].append((name, arm, first[ad, "A"], "Each person was assigned to one ad at random.",
                                           "The copy, button and picture changed.",
                                           "Audience, city, dates and spend were the same.", REPORTED))
        requests.append({
            "case_id": case, "campaign_id": f"campaign_{n + 1:02d}",
            "question": q["question"].format(ad1=ads[n, 1], ad2=ads[n, 2]), "as_of": AS_OF,
            "decision_deadline": "2026-11-22", "budget_usd": q["budget"],
            "objective": q.get("objective", "cost_per_outcome"), "success_event": event,
            "outcome_value_usd": q.get("value", ""), "incentive_cost_usd": "", "secondary_metric": metric,
            "secondary_operator": "<=", "secondary_limit_pct": q["limit"]})

    for name, columns in COLUMNS.items():
        db = sqlite3.connect(out / f"{name}.sqlite")
        names = columns.split()
        db.execute(f"CREATE TABLE {name} ({', '.join(names)})")
        db.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(names))})", tables[name])
        db.commit()
        db.close()
    with open(out / "marketing_requests.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, list(requests[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(requests)
    print(f"wrote {len(requests)} requests to {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "dataset")
    parser.add_argument("--replace", action="store_true", help="delete the folder first if it exists")
    args = parser.parse_args()
    if args.replace and args.out.exists():
        shutil.rmtree(args.out)
    build(args.out)
