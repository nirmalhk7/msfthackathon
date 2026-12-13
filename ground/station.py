"""Space Race company plane. One observer process per database."""

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
from websockets.sync.client import connect

HOST = "space-race.durableintel.com"
COMPANY = "/v1/company/"
MARKETS = ("/v1/market/macro", "/v1/market/orderbook", "/v1/rfps", "/v1/p2p/listings")


class API:
    def __init__(self, token: str, transport=None):
        self.client = httpx.Client(
            base_url="https://" + HOST,
            headers={
                "Authorization": "Bearer " + token,
                "Accept-Encoding": "gzip",
                "X-Spacerace-Source": "daemon",
            },
            transport=transport,
            timeout=10,
        )

    def close(self):
        self.client.close()

    def get(self, path: str) -> dict:
        for delay in (0.35, 0.8, 1.6, None):
            try:
                return self.client.get(path).raise_for_status().json()
            except httpx.HTTPStatusError as exc:
                if delay is None or exc.response.status_code not in (
                    429,
                    502,
                    503,
                    504,
                ):
                    raise
                delay = max(delay, float(exc.response.headers.get("retry-after", 0)))
            except httpx.TransportError:
                if delay is None:
                    raise
            time.sleep(delay)

    def post(self, path: str, body: dict | None = None) -> dict:
        return self.client.post(path, json=body).raise_for_status().json()


class Station:
    def __init__(self, path: Path, company: str, api: API):
        self.plan = []
        self.recover = False
        self.live_after = None
        self.api = api
        self.company = company
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS owner(company TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,epoch INTEGER,cursor INTEGER DEFAULT 0,started TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS packets(run INTEGER,seq INTEGER,tick INTEGER,kind TEXT,raw TEXT,PRIMARY KEY(run,seq));
        CREATE TABLE IF NOT EXISTS gaps(run INTEGER,first INTEGER,last INTEGER);
        CREATE TABLE IF NOT EXISTS snapshots(path TEXT,at TEXT DEFAULT CURRENT_TIMESTAMP,raw TEXT);
        CREATE TABLE IF NOT EXISTS intents(run INTEGER,name TEXT,key TEXT,body TEXT,status TEXT,response TEXT,PRIMARY KEY(run,name));
        """)
        with self.db:
            self.db.execute(
                "INSERT INTO owner SELECT ? WHERE NOT EXISTS(SELECT 1 FROM owner)",
                (company,),
            )
            if self.db.execute("select company from owner").fetchone()[0] != company:
                raise ValueError("database belongs to another company")
        self.run, self.epoch, self.cursor = self.db.execute(
            "select id,epoch,cursor from runs order by id desc limit 1"
        ).fetchone() or (None, None, 0)

    def snapshot(self, path):
        data = self.api.get(path)
        with self.db:
            self.db.execute(
                "insert into snapshots(path,raw) values(?,?)", (path, json.dumps(data))
            )
        return data

    def markets(self):
        for path in MARKETS:
            self.snapshot(path)

    def header(self, h):
        if h["company_id"] != self.company:
            raise ValueError("wrong company")
        reset = self.run is not None and (
            self.epoch != h["stream_epoch"] or h["latest_seq"] < self.cursor
        )
        if reset:
            self.plan = []
        if self.run is None or reset:
            with self.db:
                run = self.db.execute(
                    "insert into runs(epoch) values(?)", (h["stream_epoch"],)
                ).lastrowid
            self.run, self.epoch, self.cursor = run, h["stream_epoch"], 0
        before_gap = self.cursor
        end = (h.get("min_available_seq") or 1) - 1
        if end > self.cursor:
            with self.db:
                self.db.execute(
                    "insert into gaps values(?,?,?)", (self.run, self.cursor + 1, end)
                )
                self.db.execute("update runs set cursor=? where id=?", (end, self.run))
            self.cursor = end
        if reset or end > before_gap:
            self.live_after = h["current_tick"]
            if self.recover:
                self.snapshot(COMPANY + "state")
        return reset

    def save(self, p):
        seq = p["seq"]
        if seq <= self.cursor:
            return
        if seq != self.cursor + 1:
            raise ValueError("noncontiguous stream")
        with self.db:
            self.db.execute(
                "insert into packets values(?,?,?,?,?)",
                (self.run, seq, p["tick"], p["kind"], json.dumps(p)),
            )
            self.db.execute("update runs set cursor=? where id=?", (seq, self.run))
        self.cursor = seq

    def backfill(self):
        while True:
            before = self.cursor
            page = self.api.get(COMPANY + f"stream?after_seq={before}&limit=1000")
            if self.header(page):
                continue
            for p in page["packets"]:
                self.save(p)
            if not page["has_more"]:
                break
            if self.cursor <= before:
                raise ValueError("stalled backfill")

    def receive(self, p: dict):
        if p["kind"] == "hello":
            self.live_after = p["current_tick"]
            if self.header(p):
                self.backfill()
        elif p["kind"] == "stream_lagged":
            self.backfill()
        else:
            if self.run is None:
                raise ValueError("missing hello")
            if p["seq"] > self.cursor + 1:
                run = self.run
                self.backfill()
                if run != self.run:
                    raise ValueError("epoch changed during replay")
            if p["seq"] <= self.cursor:
                return
            self.save(p)
            if (
                p["kind"] == "telemetry_pulse"
                and self.live_after is not None
                and p["tick"] > self.live_after
            ):
                self.live_after = p["tick"]
                self.dispatch(p)
            elif p["kind"] in (
                "event",
                "command_queued",
                "order_fill",
                "action_receipt",
            ):
                print(
                    p["tick"], p["seq"], p["kind"], p["data"].get("ok", ""), flush=True
                )

    def dispatch(self, p):
        data = p["data"]
        for item in self.plan:
            if (item["epoch"], item["tick"]) != (self.epoch, p["tick"]):
                continue
            if (
                item.get("clear")
                and (data.get("home_weather") or {}).get("clearance") != "clear"
            ):
                continue
            if item.get("assembly") and not any(
                a["assembly_id"] == item["assembly"]
                and a.get("link_tier") == "high_gain_pass"
                for a in data.get("assemblies", [])
            ):
                continue
            self.submit(item["name"], item["action"])

    def session(self, dial=connect, smoke=False):
        ticket = self.api.post(COMPANY + "ws-ticket")["ticket"]
        query = urlencode({"ticket": ticket, "after_seq": self.cursor})
        with dial(
            f"wss://{HOST}/ws/company/stream?{query}", max_size=None, proxy=None
        ) as ws:
            if smoke:
                hello = json.loads(ws.recv(timeout=15))
                self.receive(hello)
                while self.cursor < hello["latest_seq"]:
                    self.receive(json.loads(ws.recv(timeout=15)))
                return
            for frame in ws:
                self.receive(json.loads(frame))

    def submit(self, name: str, action: dict):
        if self.run is None:
            raise ValueError("wait for hello")
        raw = json.dumps(action, sort_keys=True, allow_nan=False)
        key = hashlib.sha256(
            json.dumps([self.company, self.epoch, name, raw]).encode()
        ).hexdigest()
        with self.db:
            if not self.db.execute(
                "insert or ignore into intents values(?,?,?,?,'unknown',NULL)",
                (self.run, name, key, raw),
            ).rowcount:
                if (
                    self.db.execute(
                        "select key from intents where run=? and name=?",
                        (self.run, name),
                    ).fetchone()[0]
                    != key
                ):
                    raise ValueError("intent name reused")
                return
        result = self.api.post(
            COMPANY + "actions", {"actions": [action], "idempotency_key": key}
        )
        with self.db:
            self.db.execute(
                "update intents set status=?,response=? where run=? and name=?",
                (
                    "queued" if result.get("queued") == 1 else "unknown",
                    json.dumps(result),
                    self.run,
                    name,
                ),
            )

    def latest(self, path):
        row = self.db.execute(
            "select raw from snapshots where path=? order by rowid desc limit 1",
            (path,),
        ).fetchone()
        return json.loads(row[0]) if row else {}

    def finance(self):
        board = self.latest("/v1/leaderboard")
        rows = board.get("leaderboard", [])
        for row in rows:
            score = row["score"]
            if score["company_id"] == self.company:
                return dict(
                    tick=board["tick"],
                    rank=row["rank"],
                    companies=len(rows),
                    behind_leader=round(
                        max(r["score"]["net_economic_value"] for r in rows)
                        - score["net_economic_value"],
                        2,
                    ),
                    **score,
                )

    def compute(self, port):
        catalog = self.latest("/v1/catalog")
        market = self.latest("/v1/market/macro")
        site = next(
            (p for p in catalog.get("earth_spaceports", []) if p["id"] == port), None
        )
        if not site or not market.get("sectors"):
            return
        modules = {m["kind"]: m for m in catalog["modules"]}
        counts = {
            "frame_orbital": 1,
            "solar_array": 3,
            "radiator": 2,
            "battery_bank": 1,
            "comms_relay": 1,
            "compute_cluster": 1,
        }

        def total(field):
            return sum(modules[k][field] * n for k, n in counts.items())

        cost = round(total("import_cost") * site["manufacturing_cost_mult"], 2)
        return dict(
            market_tick=market["tick"],
            mass_t=total("mass_t"),
            module_cost=cost,
            **margin(market["sectors"]["orbital_compute"], 4.5, 100, 0, cost),
        )

    def status(self):
        latest = self.db.execute(
            "select raw from packets where run=? and kind='telemetry_pulse' order by seq desc limit 1",
            (self.run,),
        ).fetchone()
        pulse = json.loads(latest[0]) if latest else {}
        data = pulse.get("data", {})
        receipts = []
        for seq, raw in self.db.execute(
            "select seq,raw from packets where run=? and kind='action_receipt' order by seq desc limit 20",
            (self.run,),
        ):
            result = json.loads(raw)["data"]
            receipts.append(
                [
                    seq,
                    "failed"
                    if not result.get("ok")
                    else "deferred"
                    if "queued_for_pass_tick" in result
                    else "succeeded",
                ]
            )
        return {
            "receipts": receipts[::-1],
            "finance": self.finance(),
            "compute_estimate": self.compute(data.get("home_spaceport_id")),
            "assemblies": data.get("assemblies", []),
            "tick": pulse.get("tick"),
            "cash": data.get("cash"),
            "weather": data.get("home_weather"),
            "company": self.company,
            "epoch": self.epoch,
            "run": self.run,
            "cursor": self.cursor,
            "counts": dict(
                self.db.execute(
                    "select kind,count(*) from packets where run=? group by kind",
                    (self.run,),
                )
            ),
            "gaps": self.db.execute(
                "select first,last from gaps where run=?", (self.run,)
            ).fetchall(),
            "intents": dict(
                self.db.execute(
                    "select name,status from intents where run=?", (self.run,)
                )
            ),
        }


def margin(sector, output, connected_ticks, running_cost_per_tick, module_cost):
    """Estimate incremental cash vs holding, at constant competing supply."""
    price = sector["base_price_usd"] / (
        1 + 0.65 * (sector["tick_world_supply"] + output) / sector["demand_capacity"]
    )
    gross = price * output
    return {
        "gross_per_connected_tick": round(gross, 2),
        "connected_ticks": connected_ticks,
        "available_for_launch": round(
            (gross - running_cost_per_tick) * connected_ticks - module_cost, 2
        ),
    }
