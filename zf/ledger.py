"""SQLite ledger: every order we place, what it cost, what it delivered.

stdlib sqlite3, WAL mode, safe for the threaded executor.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id       TEXT,
    panel_order_id INTEGER,
    service        INTEGER,
    service_name   TEXT,
    family         TEXT,
    link           TEXT,
    qty            INTEGER,
    runs           INTEGER,
    interval       INTEGER,
    wave           INTEGER,
    status         TEXT,
    charge         REAL,
    start_count    INTEGER,
    remains        INTEGER,
    delivered      INTEGER,
    cost           REAL,
    created_at     TEXT,
    updated_at     TEXT,
    error          TEXT
);
CREATE TABLE IF NOT EXISTS refills (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    order_row_id   INTEGER,
    panel_order_id INTEGER,
    refill_id      INTEGER,
    status         TEXT,
    created_at     TEXT,
    updated_at     TEXT
);
CREATE TABLE IF NOT EXISTS spend (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    day        TEXT,
    amount     REAL,
    note       TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS campaigns (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id   TEXT UNIQUE,
    name       TEXT,
    spec       TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS free_targets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    platform       TEXT,
    kind           TEXT,
    link           TEXT,
    target_id      TEXT,
    label          TEXT,
    pinned         INTEGER DEFAULT 0,
    enabled        INTEGER DEFAULT 1,
    source         TEXT,
    last_claim_at  REAL,
    next_check_at  REAL,
    last_status    TEXT,
    last_message   TEXT,
    claims         INTEGER DEFAULT 0,
    delivered      INTEGER DEFAULT 0,
    created_at     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_free_targets_link ON free_targets(link, platform, kind);
CREATE TABLE IF NOT EXISTS free_claims (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    service     INTEGER,
    service_key TEXT,
    link        TEXT,
    device      TEXT,
    result      TEXT,
    message     TEXT,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_open ON orders(status, group_id);
CREATE INDEX IF NOT EXISTS idx_orders_link ON orders(link, family);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Ledger:
    def __init__(self, path="./data/zefame.db"):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    @property
    def conn(self):
        return self._conn

    @property
    def lock(self):
        return self._lock

    # ------------------------------------------------------------ campaigns
    def save_campaign(self, group_id, name, spec_json):
        with self._lock:
            self._conn.execute(
                "INSERT INTO campaigns(group_id,name,spec,created_at) VALUES(?,?,?,?) "
                "ON CONFLICT(group_id) DO UPDATE SET name=excluded.name, spec=excluded.spec",
                (group_id, name, spec_json, now()),
            )
            self._conn.commit()

    # --------------------------------------------------------------- orders
    def add_order(self, **kw):
        fields = ("group_id", "panel_order_id", "service", "service_name", "family", "link",
                  "qty", "runs", "interval", "wave", "status", "charge", "start_count",
                  "remains", "delivered", "cost", "error")
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        vals = [kw.get(f) for f in fields]
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO orders({cols},created_at,updated_at) VALUES({marks},?,?)",
                (*vals, now(), now()),
            )
            self._conn.commit()
            return cur.lastrowid

    def update_order(self, panel_order_id, **kw):
        if not kw:
            return
        sets = ", ".join(f"{k}=?" for k in kw)
        with self._lock:
            self._conn.execute(
                f"UPDATE orders SET {sets}, updated_at=? WHERE panel_order_id=?",
                (*kw.values(), now(), panel_order_id),
            )
            self._conn.commit()

    def get_order(self, panel_order_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM orders WHERE panel_order_id=?", (panel_order_id,)
            ).fetchone()
        return dict(row) if row else None

    def orders(self, group_id=None, family=None, link=None, open_only=False):
        q = "SELECT * FROM orders WHERE panel_order_id IS NOT NULL"
        args = []
        if group_id:
            q += " AND group_id=?"
            args.append(group_id)
        if family:
            q += " AND family=?"
            args.append(family)
        if link:
            q += " AND link=?"
            args.append(link)
        if open_only:
            q += " AND status NOT IN ('Completed','Canceled','Failed','Partial')"
        q += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(q, args).fetchall()
        return [dict(r) for r in rows]

    def open_orders(self):
        return [o for o in self.orders(open_only=True)]

    # -------------------------------------------------------------- refills
    def add_refill(self, order_row_id, panel_order_id, refill_id):
        with self._lock:
            self._conn.execute(
                "INSERT INTO refills(order_row_id,panel_order_id,refill_id,status,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?)",
                (order_row_id, panel_order_id, refill_id, "Pending", now(), now()),
            )
            self._conn.commit()

    def open_refills(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM refills WHERE status='Pending'").fetchall()
        return [dict(r) for r in rows]

    def update_refill(self, refill_id, status):
        with self._lock:
            self._conn.execute(
                "UPDATE refills SET status=?, updated_at=? WHERE refill_id=?",
                (status, now(), refill_id),
            )
            self._conn.commit()

    # ------------------------------------------------------------- settings
    def set_setting(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
            self._conn.commit()

    def get_setting(self, key, default=None):
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, ValueError):
            return default

    # ---------------------------------------------------------- free claims
    def add_free_claim(self, service, service_key, link, device, result, message=""):
        with self._lock:
            self._conn.execute(
                "INSERT INTO free_claims(service,service_key,link,device,result,message,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (service, service_key, link, device, result, (message or "")[:400], now()),
            )
            self._conn.commit()

    def free_claims(self, service_key=None):
        q = "SELECT * FROM free_claims"
        args = []
        if service_key:
            q += " WHERE service_key=?"
            args.append(service_key)
        q += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(q, args).fetchall()
        return [dict(r) for r in rows]

    def last_free_claim(self, service_key, link=None):
        rows = self.free_claims(service_key=service_key)
        if link:
            rows = [r for r in rows if r.get("link") == link]
        return rows[-1] if rows else None

    # ---------------------------------------------------------------- spend
    def record_spend(self, amount, note=""):
        with self._lock:
            self._conn.execute(
                "INSERT INTO spend(day,amount,note,created_at) VALUES(?,?,?,?)",
                (today(), float(amount or 0), note, now()),
            )
            self._conn.commit()

    def spend_today(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(amount),0) AS s FROM spend WHERE day=?", (today(),)
            ).fetchone()
        return float(row["s"] or 0)

    def spend_total(self):
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(SUM(amount),0) AS s FROM spend").fetchone()
        return float(row["s"] or 0)

    # ----------------------------------------------------------- aggregates
    def delivered_for(self, link, family):
        """Units this campaign actually delivered (qty - remains)."""
        rows = self.orders(link=link, family=family)
        total = 0
        for r in rows:
            if r.get("delivered") is not None:
                total += int(r["delivered"])
            elif r.get("qty") and r.get("status") == "Completed":
                total += int(r["qty"])
        return total

    def effective_for(self, link, family):
        """Units this campaign has promised or already delivered.

        An order that is still running counts as its full quantity (it is
        coming), a short/finished order counts only what actually landed, and
        an order with a pending refill counts as full again (the refill is
        going to restore it).  This is what the top-up loop measures the gap
        against, so it never orders what is already in flight.
        """
        short = {"Partial", "Canceled", "Failed", "Error"}
        total = 0
        for r in self.orders(link=link, family=family):
            qty = int(r.get("qty") or 0)
            delivered = int(r.get("delivered") or 0)
            status = (r.get("status") or "").strip()
            if status in short:
                total += delivered
            else:
                total += qty
        return total

    def promised_for(self, link, family):
        rows = self.orders(link=link, family=family)
        return sum(int(r.get("qty") or 0) for r in rows)
