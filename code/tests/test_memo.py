"""The COD memo: the worked examples, the cutoff, matching, privacy, and the ways a file can mislead it."""
import sys
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from memo.decide import Rules, decide, worst_loss_rate  # noqa: E402
from memo.importer import ImportProblem, load_case  # noqa: E402

AS_OF = date(2026, 10, 30)
COD = {k: (ROOT / f"samples/cod/{k}.csv").read_bytes() for k in ("meta", "orders", "courier")}
LATER = (ROOT / "samples/cod/courier_a_week_later.csv").read_bytes()
LEADS = {"meta": (ROOT / "samples/leads/spend.csv").read_bytes(), "leads": (ROOT / "samples/leads/leads.csv").read_bytes()}
COD_RULES = Rules(Fraction(2), "roas", no_more_than_double=True)


def by_name(plan):
    return {r["ad_set"].name[:1]: r for r in plan["rows"]}


def small(orders, spend=30000, results=None, courier=None, extra="", as_of=AS_OF, meta=None, rules=None, budget=20000):
    """A one-ad-set case from (status, status date) pairs or ready-made order lines."""
    lines = [o if isinstance(o, str) else f"{n},2026-10-22,1000,X,{o[0]},{o[1]}" for n, o in enumerate(orders, 1)]
    files = {"meta": (meta or "Reporting starts,Reporting ends,Ad set name,Amount spent (INR),Results\n"
                              f"2026-10-21,2026-10-30,X,{spend},{results or len(orders)}\n").encode(),
             "orders": ("Order number,Order date,Total,Ad set name,Delivery status,Status date" + extra + "\n"
                        + "\n".join(lines) + "\n").encode()}
    if courier:
        files["courier"] = courier.encode()
    case = load_case(files, as_of)
    return case, decide(case, rules or Rules(Fraction(1, 10), "roas"), budget, 7)


def test_example_1_moves_42000_to_b_and_18000_waits():
    plan = decide(load_case(COD, AS_OF), COD_RULES, 60000, 7)
    a, b = by_name(plan)["A"], by_name(plan)["B"]
    assert [round(float(a["results"][k]), 2) for k in ("estimate", "worst")] == [1.86, 1.78]
    assert [round(float(b["results"][k]), 2) for k in ("estimate", "worst")] == [2.35, 2.33]
    assert (a["verdict"], a["amount"], b["verdict"], b["amount"]) == ("wait", 0, "move", 42000)
    assert plan["waits"] == 18000 and plan["check"] > AS_OF


def test_example_2_funds_google_and_waits_on_meta():
    plan = decide(load_case(LEADS, AS_OF), Rules(Fraction(1100), "cost_per_lead", caps={"|Google": Fraction(30000)}), 50000, 7)
    m, g = by_name(plan)["M"], by_name(plan)["G"]
    assert [round(float(m["results"][k])) for k in ("estimate", "worst")] == [1200, 1321]
    assert [round(float(g["results"][k])) for k in ("estimate", "worst")] == [1000, 1026]
    assert (m["verdict"], g["verdict"], g["amount"], plan["waits"]) == ("wait", "move", 30000, 20000)


def test_example_3_keeps_three_sales_to_a_test_slice():
    meta = ("Reporting starts,Reporting ends,Ad set name,Amount spent (INR),Results\n"
            "2026-10-21,2026-10-30,X,900,3\n2026-10-21,2026-10-30,Y,18000,40\n")
    orders = "Order number,Order date,Ad set name,Delivery status\n" + "".join(
        f"{n},2026-10-22,{'X' if n < 3 else 'Y'},Delivered\n" for n in range(43))
    plan = decide(load_case({"meta": meta.encode(), "orders": orders.encode()}, AS_OF), Rules(), 20000, 7)
    x, y = by_name(plan)["X"], by_name(plan)["Y"]
    assert plan["metric"] == "cost_per_order"
    assert (x["results"]["estimate"], y["results"]["estimate"]) == (300, 450)
    assert (x["verdict"], x["amount"], y["verdict"], y["amount"]) == ("test", 2000, "move", 18000)


@pytest.mark.parametrize("lost,delivered,expected", [(32, 48, 0.4722), (5, 55, 0.1467), (0, 0, 0.9)])
def test_worst_loss_rate(lost, delivered, expected):
    assert float(worst_loss_rate(lost, delivered)) == pytest.approx(expected, abs=1e-4)


def test_worst_loss_rate_survives_a_large_account():
    assert 0.25 < float(worst_loss_rate(5000, 15000)) < 0.26


def test_a_later_snapshot_cannot_change_an_earlier_decision():
    then = decide(load_case(COD, AS_OF), COD_RULES, 60000, 7)
    replay = decide(load_case({**COD, "courier": LATER}, AS_OF), COD_RULES, 60000, 7)
    strip = lambda plan: [(r["ad_set"].key, r["verdict"], r["amount"], r["results"], r["check"]) for r in plan["rows"]]
    assert strip(then) == strip(replay)


def test_an_order_placed_after_the_snapshot_is_dropped():
    case, _ = small([("Delivered", "2026-10-25"), "2,2026-10-31,1000,X,Delivered,2026-10-31"])
    assert [o.number for o in case.orders] == ["1"]


def test_personal_details_do_not_survive_import():
    case = load_case(COD, AS_OF)
    kept = repr(case)
    assert "Sample Customer" not in kept and "example.com" not in kept and "0000000000" not in kept


def test_an_error_does_not_repeat_the_cell():
    with pytest.raises(ImportProblem) as e:
        small(["1,Asha Rao 9876543210,1000,X,Delivered,"])
    assert "Asha" not in str(e.value) and "row 2" in str(e.value) and "Order date" in str(e.value)


def test_a_shopify_order_on_two_rows_counts_once():
    case = load_case(COD, AS_OF)
    assert len(case.orders) == 194 and max(len(o.rows) for o in case.orders) == 3  # two order rows, one courier row


def test_unknown_status_is_pending_and_reported():
    case, _ = small([("Delivered", ""), ("Gone walkabout", "")])
    assert case.orders[1].status == "pending" and case.unknown_statuses == [("Gone walkabout", 1)]


@pytest.mark.parametrize("text,status", [("RTO In-Transit", "lost"), ("Undelivered", "pending"), ("CANCELLED", "lost"),
                                         ("Out for Delivery", "pending"), ("delivered", "delivered")])
def test_status_words(text, status):
    assert small([(text, ""), ("Delivered", "")])[0].orders[0].status == status


def test_too_few_matched_orders_waits_even_with_a_good_roas():
    _, plan = small([("Delivered", "2026-10-25")] * 50, results=100)
    assert plan["rows"][0]["verdict"] == "wait" and plan["rows"][0]["why"] == "few_matched"


def test_nothing_matched_gives_a_labelled_estimate_and_moves_nothing():
    _, plan = small([f"{n},2026-10-22,1000,,{'Delivered' if n % 4 else 'RTO'},2026-10-25" for n in range(40)], spend=10000)
    r = plan["rows"][0]
    assert r["blended"] and r["results"]["estimate"] == 3 and plan["moved"] == 0 and plan["waits"] == 20000


def test_best_case_below_the_limit_is_not_funded():
    _, plan = small([("Delivered", "2026-10-25")] * 25 + [("In transit", "")] * 5, rules=Rules(Fraction(2), "roas"))
    assert plan["rows"][0]["verdict"] == "skip" and plan["moved"] == 0


def test_test_slices_together_stay_inside_a_tenth():
    meta = "Reporting starts,Reporting ends,Ad set name,Amount spent (INR),Results\n" + "".join(
        f"2026-10-21,2026-10-30,T{i},9000,9\n" for i in range(5))
    orders = [f"{n},2026-10-22,9000,T{n % 5},Delivered,2026-10-25" for n in range(45)]
    _, plan = small(orders, meta=meta)
    assert {r["verdict"] for r in plan["rows"]} == {"test"} and plan["moved"] == 2000


def test_names_match_ignoring_case_and_spacing_but_never_by_likeness():
    meta = "Reporting starts,Reporting ends,Ad set name,Amount spent (INR),Results\n2026-10-21,2026-10-30,Night Cream,900,2\n"
    case, _ = small(["1,2026-10-22,1,night  cream,Delivered,", "2,2026-10-22,1,Night Creams,Delivered,"], meta=meta)
    assert [bool(o.ad_set) for o in case.orders] == [True, False]


def test_utm_tags_are_read_from_shopify_tags():
    case, _ = small(["1,2026-10-22,1000,,Delivered,,\"vip, utm_content:X\""], extra=",Tags")
    assert case.orders[0].ad_set == "|X"


def test_two_ad_sets_with_one_name_are_not_guessed():
    meta = ("Reporting starts,Reporting ends,Campaign name,Ad set name,Amount spent (INR),Results\n"
            "2026-10-21,2026-10-30,C1,X,900,1\n2026-10-21,2026-10-30,C2,X,900,1\n")
    case, plan = small([("Delivered", "")], meta=meta)
    assert case.orders[0].ad_set is None and plan["moved"] == 0 and any("share a name" in w for w in case.warnings)


def test_partial_refund_reduces_value_and_full_refund_is_lost():
    case, _ = small(["1,2026-10-22,1000,X,Delivered,,300", "2,2026-10-22,1000,X,Delivered,,1000"], extra=",Refunded Amount")
    assert case.orders[0].value == 700 and case.orders[1].status == "lost"


def test_shopify_alone_says_nothing_about_delivery():
    case = load_case({k: COD[k] for k in ("meta", "orders")}, AS_OF)
    plan = decide(case, COD_RULES, 60000, 7)
    assert plan["moved"] == 0 and any("courier" in w for w in case.warnings)


@pytest.mark.parametrize("change,words", [
    ({"meta": COD["meta"].replace(b"(INR)", b"(EUR)")}, "INR and USD"),
    ({"orders": COD["orders"].replace(b",INR,", b",USD,", 1)}, "one currency"),
    ({"orders": COD["orders"].replace(b"Created at", b"When")}, "orders file has no column"),
    ({"orders": b"PK\x03\x04"}, "Excel"),
    ({"orders": b""}, "Upload"),
])
def test_bad_files_say_what_to_fix(change, words):
    with pytest.raises(ImportProblem, match=words):
        load_case({**COD, **change}, AS_OF)


def test_meta_report_past_the_snapshot_is_refused():
    with pytest.raises(ImportProblem, match="runs past the snapshot"):
        load_case(COD, date(2026, 10, 28))


def test_day_first_dates():
    case, _ = small(["1,25/10/2026,1000,X,Delivered,28/10/2026"])
    assert case.orders[0].placed == date(2026, 10, 25) and case.orders[0].status_date == date(2026, 10, 28)


def test_slow_returns_make_the_worst_case_worse():
    def plan(days_to_return):
        # Ten early orders, half returned; thirty newer ones where only good news has arrived; ten still open
        lines = [f"{n},2026-10-21,1000,X,{'RTO Delivered' if n % 2 else 'Delivered'},"
                 f"2026-10-{21 + (days_to_return if n % 2 else 2)}" for n in range(10)]
        lines += [f"{n},2026-10-25,1000,X,Delivered,2026-10-27" for n in range(10, 40)]
        return small(lines + [f"{n},2026-10-29,1000,X,In Transit,2026-10-29" for n in range(40, 50)])[1]
    slow, even = plan(8), plan(2)
    assert slow["old_enough"] == date(2026, 10, 22) and even["old_enough"] is None
    assert slow["rows"][0]["results"]["worst"] < even["rows"][0]["results"]["worst"]
    assert slow["rows"][0]["rates"]["worst"] == worst_loss_rate(5, 5)
    assert slow["rows"][0]["results"]["estimate"] == even["rows"][0]["results"]["estimate"]
