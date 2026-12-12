"""SQLite evidence store. A packet and the cursor covering it commit together."""
import json
import sqlite3
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS packets(
  epoch INTEGER, seq INTEGER, tick INTEGER, kind TEXT, data TEXT, received REAL,
  PRIMARY KEY(epoch, seq));
CREATE INDEX IF NOT EXISTS packets_kind ON packets(kind, epoch, seq);
CREATE TABLE IF NOT EXISTS cursor(id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER, seq INTEGER);
CREATE TABLE IF NOT EXISTS gaps(epoch INTEGER, from_seq INTEGER, to_seq INTEGER, reason TEXT, noted REAL);
CREATE TABLE IF NOT EXISTS market(tick INTEGER, sector TEXT, price REAL, supply REAL, capacity REAL,
  PRIMARY KEY(tick, sector));
CREATE TABLE IF NOT EXISTS actions(
  key TEXT PRIMARY KEY, mission TEXT, step TEXT, payload TEXT, status TEXT,
  submitted_tick INTEGER, after_epoch INTEGER, after_seq INTEGER, response TEXT, receipts TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self, path=None):
        path = path or config.DB_PATH
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def cursor(self):
        row = self.db.execute("SELECT epoch, seq FROM cursor").fetchone()
        return (row["epoch"], row["seq"]) if row else (None, 0)

    def _set_cursor(self, epoch, seq):
        self.db.execute("INSERT INTO cursor VALUES(1,?,?) ON CONFLICT(id) DO UPDATE "
                        "SET epoch=excluded.epoch, seq=excluded.seq", (epoch, seq))

    def reset_epoch(self, epoch):
        with self.db:
            self._set_cursor(epoch, 0)

    def add_packets(self, epoch, packets):
        """Insert contiguous-or-newer packets. Returns how many were new."""
        new = 0
        with self.db:
            current, last = self.cursor()
            if current != epoch:
                last = 0
            for p in sorted(packets, key=lambda p: p["seq"]):
                new += self.db.execute(
                    "INSERT OR IGNORE INTO packets VALUES(?,?,?,?,?,?)",
                    (epoch, p["seq"], p["tick"], p["kind"], json.dumps(p["data"]), time.time())).rowcount
                last = max(last, p["seq"])
            self._set_cursor(epoch, last)
        return new

    def add_gap(self, epoch, start, end, reason):
        if end >= start:
            with self.db:
                self.db.execute("INSERT INTO gaps VALUES(?,?,?,?,?)", (epoch, start, end, reason, time.time()))

    def packets(self, kind, epoch=None, after_seq=0, limit=1000):
        epoch = self.cursor()[0] if epoch is None else epoch
        rows = self.db.execute("SELECT * FROM packets WHERE kind=? AND epoch=? AND seq>? ORDER BY seq LIMIT ?",
                               (kind, epoch, after_seq, limit))
        return [{"seq": r["seq"], "tick": r["tick"], "data": json.loads(r["data"])} for r in rows]

    def latest(self, kind):
        row = self.db.execute("SELECT seq, tick, data, received FROM packets WHERE kind=? AND epoch=? "
                              "ORDER BY seq DESC LIMIT 1", (kind, self.cursor()[0])).fetchone()
        return row and {"seq": row["seq"], "tick": row["tick"], "data": json.loads(row["data"]),
                        "received": row["received"]}

    def add_market(self, macro):
        with self.db:
            for name, s in macro["sectors"].items():
                self.db.execute("INSERT OR REPLACE INTO market VALUES(?,?,?,?,?)",
                                (macro["tick"], name, s["clearing_price_usd"], s["tick_world_supply"],
                                 s["demand_capacity"]))

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, json.dumps(value)))
