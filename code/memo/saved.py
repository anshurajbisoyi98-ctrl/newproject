"""Saved memos in PostgreSQL: the memo's figures and how they turned out. Orders and uploaded files never come here."""
import hashlib
import secrets

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

MOST = 50  # saved memos one browser can keep
TABLE = """CREATE TABLE IF NOT EXISTS memos (
    id text PRIMARY KEY,
    owner text NOT NULL,
    created timestamptz NOT NULL DEFAULT now(),
    sample text,
    headline jsonb NOT NULL,
    record jsonb NOT NULL,
    outcome jsonb)"""
INDEX = "CREATE INDEX IF NOT EXISTS memos_by_owner ON memos (owner, created DESC)"


class Full(Exception):
    """This browser already keeps as many memos as it may."""


class Saved:
    def __init__(self, url):
        self.url, self.ready = url, False

    def run(self, sql, values=()):
        with psycopg.connect(self.url, connect_timeout=10, row_factory=dict_row) as db:
            if not self.ready:
                db.execute("SELECT pg_advisory_xact_lock(7201)")  # two first visits at once would both create it
                db.execute(TABLE)
                db.execute(INDEX)
            cursor = db.execute(sql, values)
            rows = cursor.fetchall() if cursor.description else []
        self.ready = True
        return rows

    @staticmethod
    def owner(cookie):
        """The browser holds the secret; the database holds only its hash."""
        return hashlib.sha256(cookie.encode()).hexdigest()

    def add(self, cookie, headline, record, sample=None):
        owner, key = self.owner(cookie), secrets.token_urlsafe(12)
        if self.run("SELECT count(*) AS n FROM memos WHERE owner = %s", (owner,))[0]["n"] >= MOST:
            raise Full
        self.run("INSERT INTO memos (id, owner, sample, headline, record) VALUES (%s, %s, %s, %s, %s)",
                 (key, owner, sample, Jsonb(list(headline)), Jsonb(record)))
        return key

    def all(self, cookie):
        return self.run("SELECT id, created, headline, record, outcome FROM memos WHERE owner = %s ORDER BY created DESC",
                        (self.owner(cookie),))

    def one(self, cookie, key):
        rows = self.run("SELECT * FROM memos WHERE id = %s AND owner = %s", (key, self.owner(cookie)))
        return rows[0] if rows else None

    def turned_out(self, cookie, key, outcome):
        self.run("UPDATE memos SET outcome = %s WHERE id = %s AND owner = %s", (Jsonb(outcome), key, self.owner(cookie)))

    def delete(self, cookie, key):
        self.run("DELETE FROM memos WHERE id = %s AND owner = %s", (key, self.owner(cookie)))
