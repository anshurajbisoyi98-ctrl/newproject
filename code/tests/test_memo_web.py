"""The note reader, the page, the saved record and the check-back. No test calls a real model."""
import io
import json
import os
import re
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from agent.llm import ModelError, load_env  # noqa: E402
from memo import notes  # noqa: E402
from memo.record import money  # noqa: E402
from memo.web import NO_RULES, create_app  # noqa: E402

COD = ROOT / "samples/cod"


class Model:
    """Stands in for agent.llm.Client and keeps what it was sent."""
    def __init__(self, answer=None):
        self.answer, self.sent, self.roles = answer, [], {}

    def available(self, provider):
        return self.answer is not None

    def generate(self, role, system, user, schema, **_):
        self.sent.append(user)
        if self.answer is None:
            raise ModelError("no provider key is set")
        return self.answer, {}


def page(model=None):
    return create_app(model or Model()).test_client()


def upload(client, note="", **change):
    data = {"budget": "60000", "days_left": "7", "as_of": "2026-10-30", "note": note}
    for kind in ("meta", "orders", "courier"):
        data[kind] = (io.BytesIO(change.get(kind, (COD / f"{kind}.csv").read_bytes())), f"{kind}.csv")
    return client.post("/start", data=data | change.get("form", {}), follow_redirects=True)


def key_of(response):
    return response.request.path.split("/")[2]


def test_sample_gives_the_memo_without_a_key():
    c = page()
    rules = c.post("/sample/cod", follow_redirects=True)
    assert b"Check these yourself" not in rules.data  # "we have 60,000 left" is the budget, not a rule
    assert b'value="2"' in rules.data and b"below 2x on delivered orders" in rules.data
    memo = c.post(f"/case/{key_of(rules)}/memo", data={"limit": "2", "metric": "roas", "double": "on", "min": "20"},
                  follow_redirects=True).get_data(as_text=True)
    assert "Move ₹42,000 to B: Night cream lookalike now." in memo and "₹18,000 waits until 4 November 2026" in memo
    assert "Sample Customer" not in memo and "example.com" not in memo


def test_lead_sample():
    c = page()
    rules = c.post("/sample/leads", follow_redirects=True)
    memo = c.post(f"/case/{key_of(rules)}/memo", data={"limit": "1100", "cap1": "30,000"}, follow_redirects=True)
    assert "Move ₹30,000 to Google now." in memo.get_data(as_text=True)


def test_no_key_falls_back_to_the_form():
    r = upload(page(), note="Nothing below 2x")
    assert r.status_code == 200 and "no API key" in r.get_data(as_text=True).replace("There&#39;s ", "")


def test_a_stalled_model_does_not_hold_up_the_page(monkeypatch):
    monkeypatch.setattr(notes, "WAIT_SECONDS", 0.05)
    model = Model(NO_RULES)
    model.generate = lambda *a, **k: threading.Event().wait(5)
    r = upload(page(model), note="Nothing below 2x")
    assert r.status_code == 200 and "Enter its rules below" in r.get_data(as_text=True)


def test_only_the_note_and_ad_set_names_reach_the_model():
    model = Model(NO_RULES)
    upload(page(model), note="Nothing below 2x")
    assert len(model.sent) == 1
    assert json.loads(model.sent[0]) == {"note": "Nothing below 2x",
                                         "ad_sets": ["A: Serum broad", "B: Night cream lookalike"]}


def test_a_rule_that_was_not_understood_is_shown():
    r = upload(page(Model(NO_RULES)), note="Nothing below 2x. Thanks!").get_data(as_text=True)
    assert "Check these yourself" in r and "Thanks!&#34;</li>" not in r


def test_a_limit_is_required():
    c = page()
    r = c.post(f"/case/{key_of(upload(c))}/memo", data={"metric": "roas", "min": "20"})
    assert r.status_code == 400 and b"Enter the client" in r.data


def test_missing_column_can_be_chosen():
    c = page()
    r = upload(c, orders=(COD / "orders.csv").read_bytes().replace(b"Created at", b"When"))
    assert r.status_code == 400 and b"Order date" not in r.data.split(b"<form")[0] and b"Created at" in r.data
    key = r.data.split(b"/case/")[1].split(b"/")[0].decode()
    form = {"meta.name": "Ad set name", "meta.start": "Reporting starts", "meta.end": "Reporting ends",
            "meta.spend": "Amount spent (INR)", "meta.results": "Results", "meta.id": "Ad set ID",
            "orders.number": "Name", "orders.placed": "When", "orders.value": "Total", "orders.attributes": "Note Attributes",
            "courier.number": "Order number", "courier.status": "Delivery status", "courier.status_date": "Status date"}
    assert c.post(f"/case/{key}/columns", data=form).status_code == 303


def test_text_in_a_file_is_escaped():
    meta = (COD / "meta.csv").read_bytes().replace(b"A: Serum broad", b"<script>alert(1)</script>")
    assert b"<script>alert" not in upload(page(), meta=meta).data


def test_other_hosts_are_refused():
    assert page().get("/", headers={"Host": "evil.example"}).status_code == 403


def saved(c):
    key = key_of(c.post("/sample/cod", follow_redirects=True))
    c.post(f"/case/{key}/memo", data={"limit": "2", "metric": "roas", "double": "on", "min": "20"})
    return c.get(f"/case/{key}/record.json").data


def later(c, record, **form):
    return c.post("/check", data={"as_of": "2026-11-06", "record": (io.BytesIO(record), "r.json"), "orders": (
        io.BytesIO((COD / "orders.csv").read_bytes()), "o.csv"), "courier": (
        io.BytesIO((COD / "courier_a_week_later.csv").read_bytes()), "c.csv")} | form)


def test_record_holds_no_customer_details_or_order_numbers():
    text = saved(page()).decode()
    assert "Customer" not in text and "#1001" not in text and '"amount": 42000' in text


def test_check_back_reports_both_ad_sets():
    c = page()
    r = later(c, saved(c)).get_data(as_text=True)
    assert "74 delivered, 50 lost, 0 in transit" in r and "1.85x" in r and "Misses the limit" in r  # 74,000 / 40,000
    assert "64 delivered, 6 lost, 0 in transit" in r and "2.35x" in r and "Meets the limit" in r    # 70,400 / 30,000


@pytest.mark.parametrize("record,form,words", [
    (b"not json", {}, "JSON file"), (b"[]", {}, "memo record"), (b'{"format": "cod-memo-1"}', {}, "memo record"),
    (None, {"as_of": "2026-10-30"}, "later snapshot date")])
def test_check_back_explains_a_bad_upload(record, form, words):
    c = page()
    r = later(c, record or saved(c), **form)
    assert r.status_code == 400 and words in r.get_data(as_text=True)


def found(**rules):
    return {**NO_RULES, **rules}


def test_hinglish_rules_with_short_numbers_are_kept():
    note = "2.5x se neeche kuch bhi scale mat karna, aur Retarget pe max 10k"
    r = notes.check(found(limit={"metric": "roas", "value": "2.5", "quote": "2.5x se neeche kuch bhi scale mat karna"},
                          caps=[{"ad_set": "Retarget", "amount": "10000", "quote": "Retarget pe max 10k"}]), note, ["Retarget"])
    assert r["limit"]["value"] == 2.5 and r["caps"][0]["amount"] == 10000 and not r["dropped"] and not r["unread"]


@pytest.mark.parametrize("item", [
    {"limit": {"metric": "roas", "value": "3", "quote": "Nothing below 2x"}},
    {"limit": {"metric": "roas", "value": "2", "quote": "Only above 2x"}},
    {"caps": [{"ad_set": "Ghost", "amount": "2", "quote": "Nothing below 2x"}]},
    {"no_more_than_double": {"applies": True, "quote": "never double"}}])
def test_a_rule_the_note_does_not_support_is_dropped(item):
    r = notes.check(found(**item), "Nothing below 2x", ["X"])
    assert r["dropped"] and not r["limit"] and not r["caps"] and not r["no_more_than_double"] and r["unread"]


def test_rupees_are_grouped_the_indian_way():
    assert [money(v, "INR") for v in (900, 18000, 1234567)] == ["₹900", "₹18,000", "₹12,34,567"]


def test_the_start_page_shares_the_websites_design():
    page = create_app(hosts=["localhost"]).test_client()
    html = page.get("/").get_data(as_text=True)
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))  # the demo's script finds its controls by id
    for name in ("style.css", "site.js", "scene.js", "demo-data.js"):
        assert f"/look/{name}" in html and page.get(f"/look/{name}").status_code == 200
    assert page.get("/look/index.html").status_code == 404


def test_only_a_public_address_loads_the_web_font():
    here, public = create_app().test_client().get("/"), create_app(hosts=["localhost"]).test_client().get("/")
    assert b"fonts.g" not in here.data and "fonts.g" not in here.headers["Content-Security-Policy"]
    assert b"fonts.googleapis.com" in public.data and "fonts.gstatic.com" in public.headers["Content-Security-Policy"]


def test_a_labelled_key_counts_when_the_host_sets_it(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith("GROQ_API_KEY")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY-2", "second")
    monkeypatch.setenv("GROQ_API_KEY-1", "first")
    load_env(tmp_path / "none")
    assert os.environ["GROQ_API_KEY"] == "first"
