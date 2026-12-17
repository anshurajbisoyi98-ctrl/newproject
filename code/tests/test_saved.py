"""Saved memos, against a real PostgreSQL. Set TEST_DATABASE_URL, or have a local database called doorstep_test."""
import os
import sys
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from memo.saved import Saved  # noqa: E402
from memo.web import NO_RULES, create_app  # noqa: E402
from test_memo_web import Model, key_of, upload  # noqa: E402

URL = os.environ.get("TEST_DATABASE_URL", "postgresql:///doorstep_test")


@pytest.fixture
def app():
    try:
        psycopg.connect(URL, connect_timeout=2).close()
    except psycopg.Error:
        pytest.skip("no test database")
    with psycopg.connect(URL) as db:
        db.execute("DROP TABLE IF EXISTS memos")
    return create_app(Model(), saved=Saved(URL))


def save_sample(client):
    rules = client.post("/sample/cod", follow_redirects=True)
    key = key_of(rules)
    client.post(f"/case/{key}/memo", data={"limit": "2", "metric": "roas", "double": "on", "min": "20"})
    page = client.post(f"/case/{key}/save", follow_redirects=True)
    assert page.status_code == 200
    return page.request.path, page.get_data(as_text=True)


def test_a_memo_is_saved_checked_and_deleted(app):
    c = app.test_client()
    path, page = save_sample(c)
    assert "Move ₹42,000 to B: Night cream lookalike now." in page and "1.86x" in page
    assert "Not checked yet" in c.get("/saved").get_data(as_text=True)
    later = c.post(path + "/check", data={"sample": "1"}).get_data(as_text=True)
    assert "1.85x" in later and "2.35x" in later
    assert "met the limit" in c.get("/saved").get_data(as_text=True)
    assert "2.35x, met" in c.get(path).get_data(as_text=True)
    c.post(path + "/delete")
    assert c.get(path).status_code == 404 and "Nothing saved yet" in c.get("/saved").get_data(as_text=True)


def test_another_browser_cannot_see_or_change_it(app):
    owner, other = app.test_client(), app.test_client()
    path, _ = save_sample(owner)
    save_sample(other)
    assert other.get(path).status_code == 404
    assert other.post(path + "/check", data={"sample": "1"}).status_code == 404
    assert other.post(path + "/delete").status_code == 404
    assert app.test_client().get(path).status_code == 404 and owner.get(path).status_code == 200


def test_no_order_or_browser_secret_reaches_the_database(app):
    c = app.test_client()
    save_sample(c)
    with psycopg.connect(URL) as db:
        row = str(db.execute("SELECT * FROM memos").fetchone())
    assert c.get_cookie("browser").value not in row
    orders = (Path(__file__).resolve().parents[2] / "samples/cod/orders.csv").read_text(encoding="utf-8").splitlines()[1:]
    assert not any(line.split(",")[0].strip('"') in row for line in orders)


def test_a_bad_later_file_is_explained(app):
    c = app.test_client()
    path, _ = save_sample(c)
    bad = c.post(path + "/check", data={"as_of": "2026-11-06"})
    assert bad.status_code == 400 and 'role="alert"' in bad.get_data(as_text=True)


def test_a_lost_database_still_leaves_the_memo():
    c = create_app(Model(), saved=Saved("postgresql://localhost:1/none")).test_client()
    key = key_of(c.post("/sample/cod", follow_redirects=True))
    c.post(f"/case/{key}/memo", data={"limit": "2", "metric": "roas", "min": "20"})
    assert c.post(f"/case/{key}/save").status_code == 503
    assert c.get(f"/case/{key}/memo").status_code == 200


def test_without_a_database_nothing_offers_to_save(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    c = create_app(Model()).test_client()
    assert "Saved memos" not in c.get("/").get_data(as_text=True) and c.get("/saved").status_code == 404


def test_a_public_host_answers_only_to_its_own_name(monkeypatch):
    c = create_app(Model(), hosts=["memo.example.com"]).test_client()
    assert c.get("/", headers={"Host": "memo.example.com"}).status_code == 200
    assert c.get("/").status_code == 403 and c.get("/", headers={"Host": "evil.example"}).status_code == 403


def test_strangers_cannot_use_up_the_model_key(monkeypatch):
    monkeypatch.setattr("memo.web.READS_AN_HOUR", 1)
    model = Model(NO_RULES)
    c = create_app(model, hosts=["localhost"]).test_client()
    upload(c, note="Nothing below 2x")
    page = upload(c, note="Nothing below 2x").get_data(as_text=True)
    assert len(model.sent) == 1 and "Enter its rules below" in page
