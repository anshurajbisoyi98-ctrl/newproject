"""The local page: upload, confirm the rules, read the memo. Uploads live in memory and are forgotten after an hour."""
import json
import re
import secrets
import time
from datetime import date
from fractions import Fraction
from pathlib import Path

from flask import Flask, Response, abort, redirect, render_template, request, url_for

from agent.llm import BudgetExceeded, Client, ModelError

from . import config, notes, record
from .decide import METRICS, Rules, decide
from .importer import COLUMNS, FILES, ImportProblem, guess_columns, load_case, load_later, read_table

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
KEEP_SECONDS, KEEP_CASES, MAX_MB = 3600, 20, 25
# The samples work with no key, so the answer a model would give for each note is written here. It is checked as usual.
NO_RULES = {"limit": None, "caps": [], "no_more_than_double": {"applies": False, "quote": None}, "min_orders": None}
SAMPLE_RUNS = {
    "cod": {"files": {"meta": "meta", "orders": "orders", "courier": "courier"}, "budget": 60000, "found": {
        **NO_RULES, "limit": {"metric": "roas", "value": "2", "quote": "anything that's below 2x on delivered orders"},
        "no_more_than_double": {"applies": True, "quote": "Don't more than double any ad set in sale week."}}},
    "leads": {"files": {"meta": "spend", "leads": "leads"}, "budget": 50000, "found": {
        **NO_RULES, "limit": {"metric": "cost_per_lead", "value": "1100",
                              "quote": "Keep cost per qualified lead under Rs 1,100."},
        "caps": [{"ad_set": "Google", "amount": "30000", "quote": "Google can take at most Rs 30,000 this week."}]}},
}


class Wrong(ValueError):
    """A form entry the user can fix."""


def whole(form, name, label, low=1, high=10 ** 10, empty=None):
    text = re.sub(r"[₹$,\s]", "", form.get(name, ""))
    if not text and empty is not None:
        return empty
    if not re.fullmatch(r"\d+", text) or not low <= int(text) <= high:
        raise Wrong(f"{label} must be a whole number from {low:,} to {high:,}.")
    return int(text)


def amount(text, label):
    text = re.sub(r"[₹$,\sxX]", "", text)
    if not re.fullmatch(r"\d+(?:\.\d+)?", text) or not Fraction(text):
        raise Wrong(f"{label} must be a number above zero.")
    return Fraction(text)


def snapshot(form):
    try:
        return date.fromisoformat(form.get("as_of", ""))
    except ValueError:
        raise Wrong("Enter the snapshot date, the day you exported the files.") from None


def create_app(client=None):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_MB * 2 ** 20
    app.config["MAX_FORM_MEMORY_SIZE"] = 2 ** 20
    store = {}

    def model():
        return client or Client(cap_usd=0.5)

    def has_key():
        m = model()
        return any(m.available(provider) for provider, _ in m.roles["text"])

    def keep(item):
        now = time.time()
        for key in [k for k, v in store.items() if now - v["at"] > KEEP_SECONDS]:
            del store[key]
        while len(store) >= KEEP_CASES:
            del store[min(store, key=lambda k: store[k]["at"])]
        key = secrets.token_urlsafe(12)
        store[key] = {**item, "at": now}
        return key

    def fetch(key):
        item = store.get(key)
        if not item or time.time() - item["at"] > KEEP_SECONDS:
            abort(404)
        return item

    def uploads(*kinds):
        return {k: request.files[k].read() for k in kinds if k in request.files and request.files[k].filename}

    def start_page(error=None, code=200):
        return render_template("start.html", error=error, form=request.form, today=date.today(), has_key=has_key()), code

    @app.before_request
    def local_only():
        if request.host.rsplit(":", 1)[0] not in ("localhost", "127.0.0.1"):
            abort(403)  # another site's name pointed at this machine

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = \
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; form-action 'self'; img-src data:"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(413)
    def too_big(_):
        return render_template("problem.html", title="That file is too big",
                               text=f"The limit is {MAX_MB} MB in all. Export a shorter date range."), 413

    @app.errorhandler(404)
    def gone(_):
        return render_template("problem.html", title="This memo is no longer in memory",
                               text="Files are forgotten after an hour or when the tool restarts. Upload them again."), 404

    @app.get("/")
    def start():
        return start_page()

    @app.post("/sample/<name>")
    def sample(name):
        run = SAMPLE_RUNS.get(name) or abort(404)
        folder = SAMPLES / name
        files = {k: (folder / f"{f}.csv").read_bytes() for k, f in run["files"].items()}
        note = (folder / "note.txt").read_text(encoding="utf-8").strip()
        case = load_case(files, date(2026, 10, 30))
        found = notes.check(run["found"], note, [a.name for a in case.ad_sets.values()], run["budget"])
        key = keep({"files": files, "case": case, "note": note, "found": found, "budget": run["budget"], "days_left": 7,
                    "settle": None, "sample": name, "chosen": {}})
        return redirect(url_for("rules", key=key), 303)

    @app.post("/start")
    def begin():
        try:
            files = uploads("meta", "orders", "leads", "courier")
            if files.get("orders") and files.get("leads"):
                raise Wrong("Upload an orders file or a leads file, not both.")
            item = {"files": files, "as_of": snapshot(request.form), "note": request.form.get("note", "").strip()[:5000],
                    "budget": whole(request.form, "budget", "Budget left"),
                    "days_left": whole(request.form, "days_left", "Days left", high=90),
                    "settle": whole(request.form, "settle", "Days to settle", high=90, empty=0) or None,
                    "chosen": {}, "sample": None}
            if not files.get("meta") or not (files.get("orders") or files.get("leads")):
                raise Wrong("Choose the Meta Ads Manager export and an orders or leads file.")
            for kind, data in files.items():
                read_table(kind, data)  # a file that can't be opened is fixed here, not on the columns page
        except (Wrong, ImportProblem) as e:
            return start_page(str(e), 400)
        return load(keep(item))

    def load(key):
        """Import the files, or ask for the columns when that fails."""
        item = fetch(key)
        try:
            item["case"] = load_case(item["files"], item["as_of"], item["chosen"])
        except ImportProblem as e:
            return columns_page(key, str(e), 400)
        item["found"], item["note_problem"] = None, None
        if item["note"]:
            try:
                item["found"] = notes.read_note(model(), item["note"], [a.name for a in item["case"].ad_sets.values()],
                                                item["budget"])
            except (ModelError, BudgetExceeded, KeyError, TypeError):
                item["note_problem"] = ("The note couldn't be read automatically" if has_key() else
                                        "There's no API key, so the note isn't read automatically") + \
                    ". Enter its rules below."
        return redirect(url_for("rules", key=key), 303)

    def columns_page(key, error=None, code=200):
        item, tables = fetch(key), []
        for kind, data in item["files"].items():
            headers = read_table(kind, data)[0]
            current = {**guess_columns(kind, headers), **item["chosen"].get(kind, {})}
            tables.append((kind, FILES[kind], [(role, names[0], needed, current.get(role))
                                               for role, (needed, names) in COLUMNS[kind].items()], headers))
        return render_template("columns.html", key=key, tables=tables, error=error), code

    @app.get("/case/<key>/columns")
    def columns(key):
        return columns_page(key)

    @app.post("/case/<key>/columns")
    def choose(key):
        item = fetch(key)
        item["as_of"] = item.get("as_of") or item["case"].as_of
        item["chosen"] = {kind: {role: request.form.get(f"{kind}.{role}") or None for role in COLUMNS[kind]}
                          for kind in item["files"]}
        return load(key)

    def rules_page(key, error=None, code=200):
        item = fetch(key)
        if "case" not in item:
            return columns_page(key)
        case, found, entered = item["case"], item["found"], request.form if request.method == "POST" else None
        ad_sets = list(case.ad_sets.values())
        matched = {a.key: sum(o.ad_set == a.key for o in case.orders) for a in ad_sets}
        if entered is None:
            entered = {}
            if found:
                if found["limit"]:
                    entered |= {"limit": f"{float(found['limit']['value']):g}" if found["limit"]["metric"] == "roas"
                                else str(found["limit"]["value"]), "metric": found["limit"]["metric"]}
                if found["no_more_than_double"]:
                    entered["double"] = "on"
                if found["min_orders"]:
                    entered["min"] = found["min_orders"]["value"]
                for cap in found["caps"]:
                    entered |= {f"cap{i}": str(cap["amount"]) for i, a in enumerate(ad_sets) if a.name == cap["ad_set"]}
        return render_template("rules.html", key=key, item=item, case=case, ad_sets=ad_sets, matched=matched, found=found,
                               entered=entered, error=error, min_settled=config.MIN_SETTLED, metrics=METRICS,
                               floor=config.MIN_MATCHED, money=record.money, day=record.day,
                               noun=record.THINGS[case.kind][0]), code

    @app.get("/case/<key>/rules")
    def rules(key):
        return rules_page(key)

    @app.post("/case/<key>/memo")
    def make_memo(key):
        item, form = fetch(key), request.form
        case = item.get("case") or abort(404)
        try:
            free = bool(form.get("no_limit"))
            if not free and not form.get("limit", "").strip():
                raise Wrong("Enter the client's limit, or tick \"The client set no limit\".")
            metric = "cost_per_lead" if case.kind == "leads" else form.get("metric")
            if metric not in METRICS:
                raise Wrong("Choose what the limit measures.")
            caps = {a.key: amount(form[f"cap{i}"], f"The cap on {a.name}") for i, a in enumerate(case.ad_sets.values())
                    if form.get(f"cap{i}", "").strip()}
            chosen = Rules(None if free else amount(form["limit"], "The limit"), None if free else metric, caps,
                           bool(form.get("double")), whole(form, "min", "Settled orders needed", high=10000,
                                                           empty=config.MIN_SETTLED))
        except Wrong as e:
            return rules_page(key, str(e), 400)
        item["plan"] = decide(case, chosen, item["budget"], item["days_left"], item["settle"])
        return redirect(url_for("memo", key=key), 303)

    @app.get("/case/<key>/memo")
    def memo(key):
        item = fetch(key)
        if "plan" not in item:
            return redirect(url_for("rules", key=key))
        case, plan = item["case"], item["plan"]
        order = {"move": 0, "test": 1, "wait": 2, "skip": 3}
        rows = sorted(plan["rows"], key=lambda r: (order[r["verdict"]], -r["amount"], r["ad_set"].name))
        unmatched = [o for o in case.orders if not o.ad_set]
        return render_template("memo.html", key=key, case=case, plan=plan, rows=rows, unmatched=unmatched,
                               headline=record.headline(case, plan), reason=record.reason, verdicts=record.VERDICTS,
                               assumptions=record.assumptions(case, plan), things=record.THINGS[case.kind],
                               platform=record.platform, shown=record.shown, money=record.money, day=record.day,
                               metric=METRICS[plan["metric"]], sample=item["sample"])

    @app.get("/case/<key>/record.json")
    def download(key):
        item = fetch(key)
        if "plan" not in item:
            abort(404)
        found = item["found"] or {}
        quotes = {k: found[k]["quote"] for k in ("limit", "no_more_than_double", "min_orders") if found.get(k)}
        body = json.dumps(record.build(item["case"], item["plan"], item["files"], quotes), ensure_ascii=False, indent=1)
        return Response(body, mimetype="application/json", headers={
            "Content-Disposition": f"attachment; filename=memo-{item['case'].as_of}.json"})

    @app.route("/check", methods=["GET", "POST"])
    def check():
        page = {"error": None, "old": None, "today": date.today(), "form": request.form}
        if request.method == "GET":
            return render_template("check.html", **page)
        try:
            files = uploads("record", "orders", "leads", "courier")
            if "record" not in files:
                raise Wrong("Choose the memo record, the JSON file you downloaded with the memo.")
            try:
                old = record.read(json.loads(files.pop("record")))
            except ValueError as e:
                raise e if isinstance(e, record.RecordProblem) else record.RecordProblem("The memo record isn't a JSON file.")
            case = load_later(files, snapshot(request.form), old["currency"], old["start"], old["end"],
                              [(r["key"], r["name"]) for r in old["rows"]])
            page |= {"old": old, "case": case, "rows": record.check_back(old, case), "shown": record.shown,
                     "money": record.money, "day": record.day, "verdicts": record.VERDICTS,
                     "things": record.THINGS[old["kind"]], "metric": METRICS[old["metric"]]}
        except (Wrong, ImportProblem, record.RecordProblem) as e:
            page["error"] = str(e)
        return render_template("check.html", **page), 400 if page["error"] else 200

    return app
