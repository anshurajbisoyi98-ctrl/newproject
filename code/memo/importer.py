"""Reads the uploaded CSVs into ad sets and orders. Personal columns are never copied out of the file."""
import csv
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from fractions import Fraction
from urllib.parse import unquote_plus

# What each file needs: role -> (required, accepted column names). Matched ignoring case and spacing.
COLUMNS = {
    "meta": {
        "name": (True, ["Ad set name", "Adset name", "Ad set"]),
        "start": (True, ["Reporting starts", "Day"]),
        "end": (True, ["Reporting ends", "Day"]),
        "spend": (True, ["Amount spent"]),
        "results": (True, ["Purchases", "Website purchases", "Leads", "Results"]),
        "id": (False, ["Ad set ID", "Adset ID"]),
        "campaign": (False, ["Campaign name"]),
        "value": (False, ["Purchases conversion value", "Website purchases conversion value"]),
    },
    "orders": {
        "number": (True, ["Name", "Order number", "Order ID", "Order no", "Order"]),
        "placed": (True, ["Created at", "Order date", "Date"]),
        "value": (False, ["Total", "Order value", "Order total", "Amount"]),
        "currency": (False, ["Currency"]),
        "payment": (False, ["Payment Method", "Payment type", "Payment mode"]),
        "financial": (False, ["Financial Status"]),
        "refunded": (False, ["Refunded Amount"]),
        "cancelled": (False, ["Canceled at", "Cancelled at"]),
        "status": (False, ["Delivery status", "Order status", "Shipment status", "Status"]),
        "status_date": (False, ["Status date", "Delivery status date", "Delivered date"]),
        "ad_set": (False, ["Ad set name", "Ad set ID", "Ad set", "utm_content", "utm_term"]),
        "attributes": (False, ["Note Attributes"]),
        "tags": (False, ["Tags"]),
    },
    "courier": {
        "number": (True, ["Order number", "Order ID", "Order no", "Reference number", "Order", "Name"]),
        "status": (True, ["Delivery status", "Current status", "Shipment status", "Status"]),
        "status_date": (False, ["Status date", "Last updated", "Delivered date", "Updated at"]),
    },
    "leads": {
        "number": (True, ["Lead ID", "ID", "Lead number"]),
        "placed": (True, ["Created at", "Lead date", "Created time", "Date"]),
        "status": (True, ["Lead status", "Qualified", "Status"]),
        "status_date": (False, ["Reviewed on", "Status date", "Updated at"]),
        "ad_set": (False, ["Ad set name", "Ad set ID", "Ad set", "Channel", "utm_content"]),
    },
}
FILES = {"meta": "Meta Ads Manager export", "orders": "orders file", "courier": "courier file", "leads": "leads file"}

DELIVERED = {"delivered", "shipment delivered", "delivered to consignee", "delivered to customer", "completed"}
LOST = {"returned", "return to origin", "returned to origin", "returned to seller", "returned to shipper",
        "cancelled", "canceled", "refunded", "voided", "lost", "damaged", "destroyed", "refused", "customer refused"}
PENDING = {"", "in transit", "out for delivery", "shipped", "pickup scheduled", "pickup pending", "picked up",
           "manifested", "pending", "ndr", "undelivered", "delivery attempted", "booked", "processing", "confirmed",
           "reached destination hub", "ready to ship", "unfulfilled", "fulfilled", "new"}
QUALIFIED = {"qualified", "yes", "true", "sql", "won"}
UNQUALIFIED = {"not qualified", "unqualified", "disqualified", "no", "false", "junk", "lost", "rejected"}
UNREVIEWED = {"", "new", "pending", "not reviewed", "unreviewed", "open", "contacted"}


class ImportProblem(ValueError):
    """Something in a file the user can fix. The text names the file and the column."""


@dataclass
class AdSet:
    key: str
    name: str
    ad_id: str = ""
    campaign: str = ""
    spend: Fraction = Fraction(0)
    results: int = 0
    value: Fraction | None = None  # purchase value as Meta reports it, when the export has that column
    rows: list = field(default_factory=list)  # [(file, row)]


@dataclass
class Order:
    number: str
    placed: date
    value: Fraction | None
    payment: str
    status: str               # delivered, lost or pending. For leads: qualified, not qualified, not reviewed
    status_date: date | None
    ad_set: str | None        # AdSet.key
    rows: list


@dataclass
class Case:
    kind: str                 # "orders" or "leads"
    currency: str
    as_of: date
    start: date
    end: date
    ad_sets: dict
    orders: list              # placed inside the reporting range, on or before as_of
    settle_days: list         # days to settle for every settled order in the file
    warnings: list
    unknown_statuses: list    # [(text, count)], shown to the user and not saved

    @property
    def days(self):
        return (self.end - self.start).days + 1


def squash(text):
    return re.sub(r"[\s_]+", "", str(text)).casefold()


def read_table(kind, data):
    """Headers and rows. A row's number is the one a spreadsheet shows, counting the header as row 1."""
    if data[:2] == b"PK":
        raise ImportProblem(f"The {FILES[kind]} is an Excel file. Open it, choose Save As, pick CSV, and upload that.")
    for encoding in ("utf-8-sig", "utf-16", "cp1252") if data[:2] not in (b"\xff\xfe", b"\xfe\xff") else ("utf-16",):
        try:
            text = data.decode(encoding)
            break
        except UnicodeError:
            continue
    else:
        raise ImportProblem(f"The {FILES[kind]} can't be read as text. Export it again as CSV (UTF-8).")
    first = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=first.count)
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error:
        raise ImportProblem(f"The {FILES[kind]} isn't a valid CSV. Export it again without editing it.") from None
    if not rows or not any(h.strip() for h in rows[0]):
        raise ImportProblem(f"The {FILES[kind]} is empty.")
    headers = [h.strip() for h in rows[0]]
    body = [(n, r + [""] * (len(headers) - len(r))) for n, r in enumerate(rows[1:], 2) if any(c.strip() for c in r)]
    if not body:
        raise ImportProblem(f"The {FILES[kind]} has column names but no rows.")
    return headers, body


def guess_columns(kind, headers):
    """Role -> column name, taking the first accepted name that is present."""
    seen = {}
    for h in headers:
        seen.setdefault(squash(re.sub(r"\([^)]*\)\s*$", "", h)), h)
    return {role: next((seen[squash(n)] for n in names if squash(n) in seen), None)
            for role, (_, names) in COLUMNS[kind].items()}


class Table:
    def __init__(self, kind, data, chosen=None):
        self.kind = kind
        self.headers, self.rows = read_table(kind, data)
        self.columns = guess_columns(kind, self.headers)
        for role, header in (chosen or {}).items():
            if role in self.columns:
                self.columns[role] = header if header in self.headers else None
        missing = [names[0] for role, (needed, names) in COLUMNS[kind].items() if needed and not self.columns[role]]
        if missing:
            raise ImportProblem(f"The {FILES[kind]} has no column for: {', '.join(missing)}. "
                                "Choose the right column, or add it to the export.")
        self.index = {role: self.headers.index(h) for role, h in self.columns.items() if h}

    def cell(self, row, role):
        return row[self.index[role]].strip() if role in self.index else ""

    def problem(self, n, role, what):
        return ImportProblem(f"{FILES[self.kind][0].upper()}{FILES[self.kind][1:]}, row {n}, "
                             f"column \"{self.columns[role]}\": {what}")

    def amount(self, n, row, role):
        text = re.sub(r"[₹$,\s]|^(?:rs\.?|inr|usd)", "", self.cell(row, role), flags=re.I)
        if text in ("", "-", "—"):
            return None
        if not re.fullmatch(r"\d+(?:\.\d+)?", text):
            raise self.problem(n, role, "this isn't a plain positive amount.")
        return Fraction(text)

    def date_reader(self, role, warnings):
        """One rule for the whole column, because 03/04/2026 can't be read from a single row."""
        values = [self.cell(r, role) for _, r in self.rows]
        pairs = [(int(m[1]), int(m[2])) for v in values if (m := re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-]\d{4}", v))]
        month_first = any(b > 12 for _, b in pairs)
        if month_first and any(a > 12 for a, _ in pairs):
            raise ImportProblem(f"The {FILES[self.kind]} mixes day-first and month-first dates in "
                                f"\"{self.columns[role]}\". Export it again with one date format.")
        if pairs and not month_first and not any(a > 12 for a, _ in pairs):
            warnings.append(f"Dates in \"{self.columns[role]}\" could be day-first or month-first. "
                            "They were read as day-first.")

        def read(n, row):
            text = self.cell(row, role)
            if not text:
                return None
            try:
                if m := re.match(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?!\d)", text):
                    return date(int(m[1]), int(m[2]), int(m[3]))
                if m := re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", text):
                    a, b = (int(m[2]), int(m[1])) if month_first else (int(m[1]), int(m[2]))
                    return date(int(m[3]), b, a)
            except ValueError:
                raise self.problem(n, role, "this date doesn't exist.") from None
            short = re.match(r"\d{1,2}[ -][A-Za-z]{3,9}[ -]\d{4}|[A-Za-z]{3,9} \d{1,2},? \d{4}", text)
            for form in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y") if short else ():
                try:
                    return datetime.strptime(short[0].replace("-", " ").replace(",", ""), form).date()
                except ValueError:
                    continue
            raise self.problem(n, role, "this isn't a date. Use a format like 2026-10-31.")
        return read


def load_meta(table, as_of, warnings):
    header = table.columns["spend"]
    found = re.search(r"\(([A-Za-z]{3})\)", header)
    currency = found[1].upper() if found else None
    if currency not in ("INR", "USD"):
        raise ImportProblem(f"The Meta export's spend column is \"{header}\". It must name the currency, as in "
                            "\"Amount spent (INR)\". Only INR and USD work.")
    start_of, end_of = table.date_reader("start", warnings), table.date_reader("end", warnings)
    ad_sets, starts, ends = {}, [], []
    for n, row in table.rows:
        name, ad_id = table.cell(row, "name"), table.cell(row, "id")
        if not name:
            continue  # Ads Manager's own totals row
        start, end = start_of(n, row), end_of(n, row)
        if not start or not end or end < start:
            raise table.problem(n, "start", "the reporting dates are missing or the wrong way round.")
        if start > as_of:
            continue
        if end > as_of:
            raise table.problem(n, "end", f"the report runs past the snapshot date, {as_of}. Export Meta up to that "
                                          "date, or change the snapshot date.")
        campaign = table.cell(row, "campaign")
        key = ad_id or f"{campaign}|{name}"
        a = ad_sets.setdefault(key, AdSet(key, name, ad_id, campaign))
        results = table.amount(n, row, "results") or 0
        if results != int(results):
            raise table.problem(n, "results", "this should be a whole number of results.")
        a.spend += table.amount(n, row, "spend") or 0
        a.results += int(results)
        if "value" in table.index:
            a.value = (a.value or 0) + (table.amount(n, row, "value") or 0)
        a.rows.append(("Meta export", n))
        starts.append(start)
        ends.append(end)
    ad_sets = {k: a for k, a in ad_sets.items() if a.spend}
    if not ad_sets:
        raise ImportProblem("The Meta export has no ad set with any spend on or before the snapshot date.")
    if len({(min(starts), max(ends))} | set(zip(starts, ends))) > 1 and len(set(zip(starts, ends))) < len(ad_sets):
        warnings.append("The Meta export's rows cover different dates. Daily spend uses the whole range.")
    return currency, min(starts), max(ends), ad_sets


def classify(text, good, bad, waiting):
    """delivered, lost, pending, or None when the wording is new to us."""
    words = re.sub(r"[^a-z]+", " ", text.casefold()).strip()
    if words in good:
        return "delivered"
    if words in bad or (good is DELIVERED and re.match(r"rto\b", words)):
        return "lost"  # an order already on its way back won't be paid for
    return "pending" if words in waiting else None


def matcher(ad_sets):
    """Finds an order's ad set: by ID first, then by exact name ignoring case and spacing. Never by likeness."""
    by_id = {a.ad_id: k for k, a in ad_sets.items() if a.ad_id}
    names = Counter(squash(a.name) for a in ad_sets.values())
    by_name = {squash(a.name): k for k, a in ad_sets.items() if names[squash(a.name)] == 1}

    def find(direct, *free):
        tagged = []
        for text in free:
            tagged += re.findall(r"utm_(content|term|campaign)\s*[\"']?\s*[:=]\s*[\"']?([^\n,;&|\"']+)", text, re.I)
        order = ("content", "term", "campaign")
        values = [direct] + [v for _, v in sorted(tagged, key=lambda t: order.index(t[0].lower()))]
        values = [unquote_plus(v).strip() for v in values if v.strip()]
        ids = {by_id[d] for text in (*values, *free) for d in re.findall(r"\d{6,}", text) if d in by_id}
        ids |= {by_id[v] for v in values if v in by_id}
        if ids:
            return ids.pop() if len(ids) == 1 else None
        return next((by_name[squash(v)] for v in values if squash(v) in by_name), None)
    return find, {a.name for a in ad_sets.values() if names[squash(a.name)] > 1}


def courier_updates(table, as_of, warnings):
    """Order number -> newest (status text, date, row) visible at the snapshot. A later update is ignored."""
    read_date = table.date_reader("status_date", warnings) if "status_date" in table.index else None
    out = {}
    for n, row in table.rows:
        number, when = squash(table.cell(row, "number")).lstrip("#"), read_date(n, row) if read_date else None
        hidden = when is not None and when > as_of
        new = ("" if hidden else table.cell(row, "status"), None if hidden else when, n)
        old = out.get(number)
        if old is None or (not hidden and (new[1] or date.min) >= (old[1] or date.min)):
            out[number] = new
    return out


def load_orders(kind, table, courier, currency, as_of, find, warnings):
    read_placed = table.date_reader("placed", warnings)
    read_cancel = table.date_reader("cancelled", warnings) if "cancelled" in table.index else lambda n, r: None
    read_status = table.date_reader("status_date", warnings) if "status_date" in table.index else lambda n, r: None
    updates = courier_updates(courier, as_of, warnings) if courier else {}
    words = (QUALIFIED, UNQUALIFIED, UNREVIEWED) if kind == "leads" else (DELIVERED, LOST, PENDING)
    orders, seen, unknown, undated = [], {}, Counter(), 0
    for n, row in table.rows:
        number = table.cell(row, "number")
        key = squash(number).lstrip("#")
        if not key:
            raise table.problem(n, "number", "this row has no number.")
        if key in seen:  # Shopify repeats an order on one row per product, with the order's fields left blank
            seen[key].rows.append((f"{kind} file", n))
            continue
        placed = read_placed(n, row)
        if placed is None:
            raise table.problem(n, "placed", "the date is missing.")
        if placed > as_of:
            continue
        money = table.cell(row, "currency").upper()
        if money and money != currency:
            raise table.problem(n, "currency", f"this order is in {money} but the Meta export is in {currency}. "
                                               "Use files in one currency.")
        value = table.amount(n, row, "value") if "value" in table.index else None
        refs = [(f"{kind} file", n)]
        text, when = table.cell(row, "status"), read_status(n, row)
        if when and when > as_of:
            text, when = "", None
        if key in updates:
            text, when, line = updates[key]
            refs.append(("courier file", line))
        status = classify(text, *words)
        if status is None:
            unknown[text[:40]] += 1
            status = "pending"
        cancelled = read_cancel(n, row)
        refund = table.amount(n, row, "refunded") or 0
        financial = table.cell(row, "financial").casefold().replace("_", " ")
        if cancelled and cancelled <= as_of:
            status, when = "lost", cancelled
        elif not cancelled and (financial in ("refunded", "voided") or (value and refund >= value)):
            status, when = "lost", when
        elif value and refund:
            value -= refund
        if status != "pending" and when is None:
            undated += 1
        order = Order(number, placed, value, table.cell(row, "payment")[:30], status,
                      when if status != "pending" else None,
                      find(table.cell(row, "ad_set"), table.cell(row, "attributes"), table.cell(row, "tags")), refs)
        seen[key] = order
        orders.append(order)
    if undated:
        warnings.append(f"{undated} settled {kind} have no status date. They are taken as settled on the snapshot "
                        "date, so don't use this file to replay an earlier date.")
    return orders, unknown


def load_case(files, as_of, chosen=None):
    """files: {"meta": bytes, "orders" or "leads": bytes, "courier": bytes or absent}."""
    chosen, warnings = chosen or {}, []
    if not files.get("meta") or not (files.get("orders") or files.get("leads")):
        raise ImportProblem("Upload the Meta Ads Manager export and an orders or leads file.")
    meta = Table("meta", files["meta"], chosen.get("meta"))
    return finish(files, as_of, chosen, warnings, *load_meta(meta, as_of, warnings))


def load_later(files, as_of, currency, start, end, ad_sets, chosen=None):
    """Later order files for ad sets we already know from a saved memo. The Meta export isn't needed again."""
    if not (files.get("orders") or files.get("leads")):
        raise ImportProblem("Upload the later orders or leads file.")
    known = {key: AdSet(key, name, "" if "|" in key else key) for key, name in ad_sets}
    return finish(files, as_of, chosen or {}, [], currency, start, end, known)


def finish(files, as_of, chosen, warnings, currency, start, end, ad_sets):
    kind = "leads" if files.get("leads") else "orders"
    find, repeated = matcher(ad_sets)
    if repeated:
        warnings.append(f"Several ad sets share a name ({', '.join(sorted(repeated)[:3])}). Their orders can only be "
                        "matched by ad set ID. Add the \"Ad set ID\" column to the Meta export.")
    courier = Table("courier", files["courier"], chosen.get("courier")) if files.get("courier") else None
    table = Table(kind, files[kind], chosen.get(kind))
    orders, unknown = load_orders(kind, table, courier, currency, as_of, find, warnings)
    settle = [(o.status_date - o.placed).days for o in orders
              if o.status_date and o.status_date >= o.placed]
    inside = [o for o in orders if start <= o.placed <= end]
    if not inside:
        raise ImportProblem(f"No {kind} were placed between {start} and {end}, the dates the Meta export covers. "
                            "Export both files for the same dates.")
    if len(inside) < len(orders):
        warnings.append(f"{len(orders) - len(inside)} {kind} were placed outside the Meta export's dates, "
                        f"{start} to {end}, and were left out.")
    if kind == "orders" and not courier and "status" not in table.index:
        warnings.append("The orders file has no delivery status. Shopify's export shows what was shipped, not what was "
                        "delivered, so every order still counts as in transit. Add the courier file.")
    return Case(kind, currency, as_of, start, end, ad_sets, inside, settle, warnings, unknown.most_common(10))
