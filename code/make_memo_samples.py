"""Write samples/: two invented clients, matching the worked examples. Every brand, person and figure is made up.

    python3 code/make_memo_samples.py
"""
import csv
from datetime import date, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "samples"
START, AS_OF = date(2026, 10, 21), date(2026, 10, 30)
COD_NOTE = ("Hi, for Diwali week we have 60,000 left. Don't put more into anything that's below 2x on delivered "
            "orders. Don't more than double any ad set in sale week.")
LEADS_NOTE = "Keep cost per qualified lead under Rs 1,100. Google can take at most Rs 30,000 this week."


def write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def statuses(good, bad, waiting):
    """Settled orders first and evenly mixed, so the ones still open are the newest."""
    settled = sorted([((i + 0.5) / good, "good") for i in range(good)] + [((i + 0.5) / bad, "bad") for i in range(bad)])
    return [s for _, s in settled] + ["open"] * waiting


def placed(i, total):
    return START + timedelta(days=min(9, i * 10 // total))


def cod():
    meta = [["2026-10-21", "2026-10-30", "Sindoor Skin Diwali", "A: Serum broad", "120210000000001", 40000, 124, 124000],
            ["2026-10-21", "2026-10-30", "Sindoor Skin Diwali", "B: Night cream lookalike", "120210000000002", 30000, 70, 77000]]
    write(OUT / "cod/meta.csv", ["Reporting starts", "Reporting ends", "Campaign name", "Ad set name", "Ad set ID",
                                 "Amount spent (INR)", "Results", "Purchases conversion value"], meta)
    orders, courier, later, number = [], [], [], 1001
    for ad_id, price, split in (("120210000000001", 1000, (48, 32, 44)), ("120210000000002", 1100, (55, 5, 10))):
        marks = statuses(*split)
        for i, mark in enumerate(marks):
            day, name = placed(i, len(marks)), f"#{number}"
            orders.append([name, f"customer{number}@example.com", "pending", f"{day} 11:{i % 60:02d}:00 +0530", "INR",
                           price, "Night cream" if price == 1100 else "Serum", f"Sample Customer {number}",
                           "0000000000", f"utm_source: facebook\nutm_content: {ad_id}", "Cash on Delivery (COD)"])
            if i % 25 == 3:  # Shopify's second row for an order with two products
                orders.append([name, f"customer{number}@example.com", "", f"{day} 11:{i % 60:02d}:00 +0530", "", "",
                               "Free sample sachet", "", "", "", ""])
            done = min(day + timedelta(days=2 + i % 4), AS_OF)
            now = {"good": ["Delivered", done], "bad": ["RTO Initiated", done], "open": ["In Transit", AS_OF]}[mark]
            courier.append([number, *now])
            # A week later: 18 of A's 44 came back, and 1 of B's 10
            k = i - split[0] - split[1]
            lost = (k * 18 // 44 != (k + 1) * 18 // 44) if price == 1000 else k == 4
            later.append([number, *now] if mark != "open" else
                         [number, "RTO Delivered" if lost else "Delivered", day + timedelta(days=5)])
            number += 1
    write(OUT / "cod/orders.csv", ["Name", "Email", "Financial Status", "Created at", "Currency", "Total", "Lineitem name",
                                   "Billing Name", "Billing Phone", "Note Attributes", "Payment Method"], orders)
    write(OUT / "cod/courier.csv", ["Order number", "Delivery status", "Status date"], courier)
    write(OUT / "cod/courier_a_week_later.csv", ["Order number", "Delivery status", "Status date"], later)
    (OUT / "cod/note.txt").write_text(COD_NOTE + "\n", encoding="utf-8")


def leads():
    write(OUT / "leads/spend.csv", ["Reporting starts", "Reporting ends", "Ad set name", "Amount spent (INR)", "Leads"],
          [["2026-10-21", "2026-10-30", "Meta", 36000, 150], ["2026-10-21", "2026-10-30", "Google", 36000, 60]])
    rows, number = [], 1
    for channel, split in (("Meta", (18, 72, 60)), ("Google", (30, 20, 10))):
        marks = statuses(*split)
        for i, mark in enumerate(marks):
            day = placed(i, len(marks))
            reviewed = min(day + timedelta(days=3 + i % 5), AS_OF)
            rows.append([f"L{number:03d}", day, channel, {"good": "Qualified", "bad": "Not qualified", "open": "New"}[mark],
                         "" if mark == "open" else reviewed, f"Sample Lead {number}", "0000000000"])
            number += 1
    write(OUT / "leads/leads.csv", ["Lead ID", "Lead date", "Channel", "Lead status", "Reviewed on", "Full name", "Phone"],
          rows)
    (OUT / "leads/note.txt").write_text(LEADS_NOTE + "\n", encoding="utf-8")


if __name__ == "__main__":
    cod()
    leads()
    print(f"wrote {OUT}")
