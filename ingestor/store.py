"""SQLite + JSONL storage for the recorder.

Everything is stored raw. `packets.frame_json` is the exact frame text the server
sent (WebSocket) or the exact packet object from an HTTP backfill page;
`packets.data_json` is the packet's `data` object, for easy json_extract().
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = Path(os.environ.get("RECORDER_DATA_DIR", REPO_ROOT / "data"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS packets (
    stream_epoch INTEGER NOT NULL,
    seq          INTEGER NOT NULL,
    tick         INTEGER,
    kind         TEXT,
    received_at  TEXT NOT NULL,
    source       TEXT NOT NULL,          -- 'ws' or 'backfill'
    data_json    TEXT,                   -- the packet's `data` object
    frame_json   TEXT NOT NULL,          -- whole raw frame / packet as received
    PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS packets_kind ON packets(kind);
CREATE INDEX IF NOT EXISTS packets_tick ON packets(tick);

CREATE TABLE IF NOT EXISTS control_frames (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at  TEXT NOT NULL,
    kind         TEXT NOT NULL,          -- hello | stream_lagged | epoch_change | gap | first_boot | unknown_frame | ...
    stream_epoch INTEGER,
    info_json    TEXT,                   -- our interpretation (gap range, old/new epoch, ...)
    raw_json     TEXT                    -- raw server frame, if any
);
CREATE INDEX IF NOT EXISTS control_frames_kind ON control_frames(kind);

CREATE TABLE IF NOT EXISTS snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint    TEXT NOT NULL,
    tick        INTEGER,
    fetched_at  TEXT NOT NULL,
    status      INTEGER,
    data_json   TEXT                     -- raw response body
);
CREATE INDEX IF NOT EXISTS snapshots_endpoint ON snapshots(endpoint, id);

CREATE TABLE IF NOT EXISTS cursor (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    stream_epoch INTEGER,
    last_seq     INTEGER NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE VIEW IF NOT EXISTS v_pulse AS
SELECT stream_epoch, seq, tick, received_at,
       json_extract(data_json, '$.cash')                    AS cash,
       json_extract(data_json, '$.credit_debt')             AS credit_debt,
       json_extract(data_json, '$.home_weather.clearance')  AS clearance,
       json_extract(data_json, '$.in_transit_count')        AS in_transit_count,
       json_extract(data_json, '$.command_queue_len')       AS command_queue_len,
       json_extract(data_json, '$.assemblies')              AS assemblies_json
FROM packets WHERE kind = 'telemetry_pulse';
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def one_line(text: str) -> str:
    # Raw JSON never has a literal newline inside a string, so this is lossless.
    return text.replace("\r", " ").replace("\n", " ")


class Store:
    def __init__(self, data_dir: Path = DEFAULT_DATA_DIR, scrub: str | None = None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        gi = self.data_dir / ".gitignore"
        if not gi.exists():  # keep recordings out of git even though data/ isn't in the root .gitignore
            gi.write_text("*\n")
        self.db_path = self.data_dir / "recorder.sqlite"
        self.db = sqlite3.connect(self.db_path, isolation_level=None, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self._scrub = scrub  # exact secret string to strip from anything we persist
        self._jsonl_day = None
        self._jsonl = None

    # -- helpers ---------------------------------------------------------------
    def scrub(self, text: str) -> str:
        if self._scrub and self._scrub in text:
            return text.replace(self._scrub, "<redacted>")
        return text

    def jsonl(self, source: str, raw_text: str, epoch=None) -> None:
        day = time.strftime("%Y%m%d")
        if day != self._jsonl_day:
            if self._jsonl:
                self._jsonl.close()
            self._jsonl = open(self.data_dir / f"stream-{day}.jsonl", "a", buffering=1)
            self._jsonl_day = day
        line = '{"received_at":%s,"source":%s,"epoch":%s,"frame":%s}\n' % (
            json.dumps(now_iso()), json.dumps(source), json.dumps(epoch), one_line(self.scrub(raw_text)))
        self._jsonl.write(line)

    # -- cursor ----------------------------------------------------------------
    def get_cursor(self):
        row = self.db.execute("SELECT stream_epoch, last_seq FROM cursor WHERE id = 1").fetchone()
        return (row[0], row[1]) if row else (None, 0)

    def set_cursor(self, epoch, last_seq) -> None:
        self.db.execute(
            "INSERT INTO cursor(id, stream_epoch, last_seq, updated_at) VALUES (1, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET stream_epoch=excluded.stream_epoch, "
            "last_seq=excluded.last_seq, updated_at=excluded.updated_at",
            (epoch, last_seq, now_iso()))

    # -- writes ----------------------------------------------------------------
    def insert_packets(self, epoch, packets, source: str) -> int:
        """packets: list of (frame_dict, frame_text). Inserts + advances cursor in ONE transaction.
        Returns number of new rows."""
        new = 0
        ts = now_iso()
        cur_epoch, cur_seq = self.get_cursor()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            max_seq = cur_seq if cur_epoch == epoch else 0
            for frame, text in packets:
                seq = int(frame["seq"])
                data = frame.get("data")
                c = self.db.execute(
                    "INSERT OR IGNORE INTO packets(stream_epoch, seq, tick, kind, received_at, source, data_json, frame_json) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (epoch, seq, frame.get("tick"), frame.get("kind"), ts, source,
                     self.scrub(json.dumps(data, separators=(",", ":"))) if data is not None else None,
                     self.scrub(text)))
                new += c.rowcount
                max_seq = max(max_seq, seq)
            self.set_cursor(epoch, max_seq)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return new

    def control(self, kind: str, epoch=None, info=None, raw: str | None = None) -> None:
        self.db.execute(
            "INSERT INTO control_frames(received_at, kind, stream_epoch, info_json, raw_json) VALUES (?,?,?,?,?)",
            (now_iso(), kind, epoch, json.dumps(info) if info is not None else None,
             self.scrub(raw) if raw is not None else None))

    def snapshot(self, endpoint: str, tick, status: int, body: str) -> None:
        self.db.execute(
            "INSERT INTO snapshots(endpoint, tick, fetched_at, status, data_json) VALUES (?,?,?,?,?)",
            (endpoint, tick, now_iso(), status, self.scrub(body)))

    def latest_tick(self):
        row = self.db.execute("SELECT MAX(tick) FROM packets").fetchone()
        return row[0] if row else None

    def close(self) -> None:
        if self._jsonl:
            self._jsonl.close()
        self.db.close()


def open_readonly(data_dir: Path = DEFAULT_DATA_DIR) -> sqlite3.Connection:
    path = Path(data_dir) / "recorder.sqlite"
    if not path.exists():
        raise SystemExit(f"no database at {path} (run `python3 -m ingestor.recorder run` first)")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
