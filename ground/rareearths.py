"""BnLRareEarths. One BnL trading desk, no flight or paid telemetry calls."""

import argparse
import fcntl
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import httpx
from websockets.exceptions import WebSocketException

from .station import API, COMPANY, Station

US = "co-36910"
RARE = {"rare_earths", "refined_rare"}
TARGET = 50_000_000


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def rfp_summary(r, tick):
    state = (
        "closed"
        if tick >= r["bid_deadline_tick"]
        else "upcoming"
        if tick < r["release_tick"]
        else "open"
    )
    return {
        k: r[k]
        for k in (
            "id",
            "commodity",
            "target_node",
            "quantity",
            "payout",
            "bid_deadline_tick",
            "deadline_tick",
        )
    } | {
        "state": state,
        "ceiling_per_t": r["payout"] / r["quantity"],
        "my_bid": r.get("my_bid"),
    }


def refining(asks, bids, fee):
    # One catalog batch. No credit for metals without a confirmed exit.
    for raw in asks:
        if raw["commodity"] != "rare_earths" or raw["remaining_qty"] < 1.6:
            continue
        local = [o for o in bids if o["node_id"] == raw["node_id"]]
        direct = max(
            (
                o["limit_price"] * 1.6 * (1 - fee)
                for o in local
                if o["commodity"] == "rare_earths" and o["remaining_qty"] >= 1.6
            ),
            default=0,
        )
        cost = 1.6 * raw["limit_price"] * (1 + fee)
        for bid in local:
            if bid["commodity"] == "refined_rare" and bid["remaining_qty"] >= 0.48:
                yield {
                    "node": raw["node_id"],
                    "ask": raw["id"],
                    "bid": bid["id"],
                    "raw_t": 1.6,
                    "refined_t": 0.48,
                    "metals_t": 0.3,
                    "max_processing_cost": round(
                        0.48 * bid["limit_price"] * (1 - fee) - max(cost, direct), 6
                    ),
                }


def routes(asks, bids, carriers, fee, tick):
    for ask in asks:
        for bid in bids:
            if (
                ask["commodity"] != bid["commodity"]
                or ask["company_id"] == bid["company_id"]
            ):
                continue
            local = ask["node_id"] == bid["node_id"]
            for carrier in [None] if local else carriers:
                qty = min(500, ask["remaining_qty"], bid["remaining_qty"])
                freight = 0
                if carrier:
                    if (
                        carrier["node_id"] != ask["node_id"]
                        or carrier.get("destination_node") != bid["node_id"]
                    ):
                        continue
                    qty = min(qty, carrier["capacity"])
                    freight = carrier["unit_price"]
                cost = ask["limit_price"] * (1 + fee) + freight
                net = bid["limit_price"] * (1 - fee) - cost
                yield {
                    "ask": ask,
                    "bid": bid,
                    "carrier": carrier and carrier["id"],
                    "freight_per_t": freight,
                    "tonnes": qty,
                    "cost_per_t": cost,
                    "estimated_net": round(net * qty, 6),
                    "eligible": local
                    and net > 0
                    and ask["expires_tick"] > tick + 1
                    # Buy next tick, wait out the TTL and fill stream, then submit sale.
                    and bid["expires_tick"] > tick + 4,
                }


def analyze(book, rfps=(), listings=(), messages=(), contracts=()):
    tick = book["tick"]
    fee = book["clearing_fee_bps"] / 10000
    if not 0 <= fee < 1:
        raise ValueError("invalid fee")
    orders = [
        o
        for o in book["orders"]
        if o["company_id"] != US
        and o["commodity"] in RARE
        and o["expires_tick"] > tick
        and positive(o["remaining_qty"])
        and positive(o["limit_price"])
    ]
    bids = [o for o in orders if o["side"] == "buy"]
    asks = [o for o in orders if o["side"] == "sell"]
    services = [
        s
        for s in listings
        if s["company_id"] != US
        and s["service_kind"]
        in ("haulage", "refining", "commodity_supply", "launch_rideshare")
        and positive(s["capacity"])
        and positive(s["unit_price"])
    ]
    carriers = [s for s in services if s["service_kind"] == "haulage"]
    leads = {o["company_id"] for o in asks}
    leads.update(
        s["company_id"]
        for s in services
        if s["service_kind"] == "commodity_supply"
        and "rare" in s["description"].lower()
    )
    for msg in messages:
        text = (msg["topic"] + " " + msg["body"]).lower()
        if re.search(r"\b(wtb|rfq|seeking|buying|wanted|survey)\b", text):
            continue
        if "rare" in text and re.search(
            r"\b(sell|selling|wts|offering|supply|supplier|mining|miner|available)\b",
            text,
        ):
            leads.add(msg["sender_id"])
    ranked = sorted(
        routes(asks, bids, carriers, fee, tick),
        key=lambda r: (r["eligible"], r["estimated_net"]),
        reverse=True,
    )
    requests = []
    for route in ranked:
        if not route["carrier"] or route["estimated_net"] <= 0:
            continue
        carrier = next(c for c in carriers if c["id"] == route["carrier"])
        if not all(
            re.fullmatch(r"[a-zA-Z0-9_-]+", carrier[key])
            for key in ("company_id", "node_id", "destination_node")
        ):
            continue
        requests.append(
            {
                "kind": "send_comms",
                "recipient_id": carrier["company_id"],
                "topic": "BnLRareEarths freight inquiry",
                "body": f"Please quote all-in cost and arrival tick for {route['tonnes']} t of {route['ask']['commodity']} from {carrier['node_id']} to {carrier['destination_node']}. Inquiry only.",
            }
        )
    return {
        "tick": tick,
        "bids": bids,
        "asks": asks,
        "bid_usd": sum(o["remaining_qty"] * o["limit_price"] for o in bids),
        "rfps": [
            rfp_summary(r, tick)
            for r in rfps
            if r.get("kind") == "commodity_delivery"
            and r.get("commodity") in RARE
            and positive(r.get("quantity"))
        ],
        "services": services,
        "contracts": [c for c in contracts if c["terms"].get("commodity") in RARE],
        "leads": sorted(
            c for c in leads if c != US and re.fullmatch(r"co-[a-zA-Z0-9]+", c)
        ),
        "routes": ranked,
        "freight_requests": requests,
        "refining": list(refining(asks, bids, fee)),
    }


@dataclass(frozen=True)
class Limits:
    spend: float
    tonnes: float
    min_return: float
    supplier: float

    def __post_init__(self):
        if not all(positive(n) for n in vars(self).values()):
            raise ValueError("positive finite limits required")


def progress(nev, tick, end, baseline):
    gap = max(0, TARGET - nev)
    required = gap / (end - tick) if tick < end else None
    observed = (
        (nev - baseline[1]) / (tick - baseline[0])
        if baseline and tick > baseline[0]
        else None
    )
    return {
        "nev": nev,
        "gap": gap,
        "required_per_tick": required,
        "observed_per_tick": observed,
        "behind": gap > 0
        and (required is None or observed is None or observed < required),
        "next_milestone": next(
            (n for n in (5000000, 10000000, 20000000, 35000000, TARGET) if n > nev),
            None,
        ),
    }


def limit_order(side, o, qty):
    return {
        "kind": "post_market_order",
        "side": side,
        "node_id": o["node_id"],
        "commodity": o["commodity"],
        "limit_price": o["limit_price"],
        "quantity": qty,
        "ttl_ticks": 1,
    }


def decide(s, report, cash, limits):
    if s["pending"] or any(
        c["status"]
        not in {"proposed", "completed", "cancelled", "expired", "defaulted"}
        for c in report["contracts"]
    ):
        return None
    if s["stock"]:
        for bid in sorted(report["bids"], key=lambda b: -b["limit_price"]):
            if (bid["node_id"], bid["commodity"]) != (s["node"], s["commodity"]) or bid[
                "expires_tick"
            ] <= report["tick"] + 1:
                continue
            if bid["limit_price"] * 0.995 * s["stock"] >= s["cost"] * (
                1 + limits.min_return
            ):
                return limit_order("sell", bid, min(s["stock"], bid["remaining_qty"]))
        return None
    for route in report["routes"]:
        qty = min(route["tonnes"], limits.tonnes)
        cost = route["cost_per_t"]
        if (
            route["eligible"]
            and positive(cash)
            and qty * cost <= min(cash, limits.spend, limits.supplier)
            and route["estimated_net"] >= route["tonnes"] * cost * limits.min_return
        ):
            return limit_order("buy", route["ask"], qty)
    for peer in [None, *report["leads"]]:
        if peer not in s["sent"]:
            return {
                "kind": "send_comms",
                "recipient_id": peer,
                "topic": "BnLRareEarths seeks suppliers",
                "body": "BnL Corp. seeks rare_earths and refined_rare. Please quote tonnes, node, delivered price and recurring availability. Post deliverable stock on the local order book. Inquiry only.",
            }
    return next(
        (
            request
            for request in report["freight_requests"]
            if request["recipient_id"] not in s["sent"]
        ),
        None,
    )


def settle(s, a, d):
    buy = a["side"] == "buy"
    qty = d["quantity"]
    price = d["price"]
    if (
        not positive(qty)
        or not positive(price)
        or d["buyer_id" if buy else "seller_id"] != US
        or d["node_id"] != a["node_id"]
        or d["commodity"] != a["commodity"]
        or (price > a["limit_price"] if buy else price < a["limit_price"])
    ):
        raise ValueError("unexpected fill")
    # Wire packet has no fee breakdown. Reserve the published 50 bps on each leg.
    if buy:
        s.update(node=a["node_id"], commodity=a["commodity"])
        s["stock"] += qty
        s["cost"] += qty * price + qty * price * 0.005
    else:
        if qty > s["stock"] + 1e-9:
            raise ValueError("sale exceeds inventory")
        basis = s["cost"] * qty / s["stock"]
        s["stock"] -= qty
        s["cost"] -= basis
        s["profit"] += qty * price * 0.995 - basis
        s["volume"] += qty
        if abs(s["stock"]) < 1e-9:
            s.update(stock=0, cost=0)
    s["fills"].append(d["id"])


def reconcile(s, packets, tick):
    """Single outstanding intent. Fill packets lack order IDs, so refuse ambiguity."""
    pending = s["pending"]
    if not pending:
        return
    a = pending["action"]
    receipts = [p for p in packets if p["kind"] == "action_receipt"]
    if len(receipts) > 1 or (receipts and "receipt" in pending):
        raise ValueError("ambiguous receipts")
    if receipts:
        receipt = receipts[0]
        data = receipt["data"]
        if not data["ok"]:
            raise ValueError("action rejected, review before resuming")
        if a["kind"] == "post_market_order" and not str(data["created_id"]).startswith(
            "ord-"
        ):
            raise ValueError("unexpected receipt")
        pending["receipt"] = receipt["tick"]
    for p in packets:
        if p["kind"] != "order_fill" or p["data"]["id"] in s["fills"]:
            continue
        if (
            a["kind"] != "post_market_order"
            or "receipt" not in pending
            or not pending["receipt"] <= p["tick"] <= pending["receipt"] + 1
        ):
            raise ValueError("unattributed trade")
        pending["filled"] = pending.get("filled", 0) + p["data"]["quantity"]
        if pending["filled"] > a["quantity"] + 1e-9:
            raise ValueError("overfill")
        settle(s, a, p["data"])
    if "receipt" not in pending:
        return
    if a["kind"] == "send_comms":
        s["sent"].append(a["recipient_id"])
    elif tick <= pending["receipt"] + 1:
        return
    s["pending"] = None


DB = Path(".cache/bnlrareearths.sqlite")
DEFAULTS = Limits(250000, 2, 0.15, 250000)


def status(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("select company from owner").fetchone() != (US,):
            raise ValueError("wrong owner")
        row = db.execute("select raw from desk").fetchone()
        if not row:
            raise ValueError("scan required")
        return json.loads(row[0])


def identity(api):
    me = api.get(COMPANY + "whoami")
    if me["company_id"] != US:
        raise ValueError("expected BnL Corp.")
    return me


class Desk(Station):
    def __init__(self, path, api, limits=DEFAULTS):
        super().__init__(path, US, api)
        self.limits = limits
        self.db.execute(
            "create table if not exists desk(id integer primary key,raw text)"
        )
        self.next_tick = 0
        self.activated = False

    def scan(self, receive):
        for _ in range(3):
            receive(smoke=True)
            result = self.cycle(False)
            if result["ready"]:
                break
        return result

    def persist(self, s):
        with self.db:
            self.db.execute(
                "insert or replace into desk values(1,?)",
                (json.dumps(s, allow_nan=False),),
            )

    def restore(self, live):
        row = self.db.execute("select raw from desk").fetchone()
        if not row:
            if live:
                raise ValueError("run scan before activation")
            return {
                "run": self.run,
                "stock": 0,
                "cost": 0,
                "profit": 0,
                "volume": 0,
                "pending": None,
                "sent": [],
                "fills": [],
                "baseline": None,
                "scanned": False,
            }
        s = json.loads(row[0])
        if self.run != s["run"] or (live and not s["scanned"]):
            raise ValueError("check match and rehearsal before activation")
        return s

    def cycle(self, live):
        start = time.monotonic()
        s = self.restore(live)
        api = self.api
        rfps = api.get("/v1/rfps")
        listings = api.get("/v1/p2p/listings")
        messages = api.get("/v1/comms")
        contracts = api.get("/v1/p2p/contracts")
        book = api.get("/v1/market/orderbook")
        me = identity(api)
        health = api.get("/v1/health")
        tick = health["tick"]
        end = health["default_match_ticks"]
        sources = [rfps, listings, messages, contracts, book, me]
        ready = (
            health["world_id"] == "cislunar_nea"
            and not health["paused"]
            and tick + 4 < end
            and all(0 <= tick - d["tick"] <= 1 for d in sources)
            and me["stream_latest_seq"] == self.cursor
            and time.monotonic() - start < 5
            and book["clearing_fee_bps"] == 50
            and not any(
                o["company_id"] == US and o["commodity"] in RARE for o in book["orders"]
            )
        )
        private = [
            json.loads(row[0])["data"]
            for row in self.db.execute(
                "select raw from packets where run=? and kind='dm_received' and tick>=?",
                (self.run, tick - 32),
            )
        ]
        report = analyze(
            dict(book, tick=tick),
            rfps["rfps"],
            listings["listings"],
            messages["messages"] + private,
            contracts["contracts"],
        )
        if s["pending"]:
            intent = self.db.execute(
                "select status,response from intents where run=? and name=?",
                (self.run, s["pending"]["name"]),
            ).fetchone()
            if (
                not intent
                or intent[0] != "queued"
                or json.loads(intent[1]).get("company_id") != US
            ):
                raise ValueError("unknown queue result, reconcile manually")
            cursor = s["pending"]["cursor"]
            if self.db.execute(
                "select 1 from gaps where run=? and last>?", (self.run, cursor)
            ).fetchone():
                raise ValueError("stream gap with unresolved action")
            packets = [
                json.loads(r[0])
                for r in self.db.execute(
                    "select raw from packets where run=? and seq>? order by seq",
                    (self.run, cursor),
                )
            ]
            if me["stream_latest_seq"] == self.cursor:
                reconcile(s, packets, tick)
                if s["pending"]:
                    s["pending"]["cursor"] = self.cursor
        nev = me["net_economic_value"]
        if not s["baseline"]:
            s["baseline"] = [me["tick"], nev]
        s.update(
            tick=tick,
            company=US,
            cash=me["cash_usd"],
            progress=progress(nev, me["tick"], end, s["baseline"]),
            ready=ready,
            limits=vars(self.limits),
            market=report,
            book_tick=book["tick"],
            rfp_tick=rfps["tick"],
        )
        if not live and ready:
            s["scanned"] = True
        action = (
            decide(s, report, s["cash"], self.limits)
            if ready and nev < TARGET
            else None
        )
        if live and action:
            # Persist before the network call. Unknown outcomes must never be resubmitted.
            name = f"rare-{tick}-{self.cursor}"
            s["pending"] = {
                "action": action,
                "tick": tick,
                "cursor": self.cursor,
                "name": name,
            }
            self.persist(s)
            self.submit(name, action)
        else:
            self.persist(s)
        return s

    def dispatch(self, p):
        if self.activated and p["tick"] >= self.next_tick:
            s = self.cycle(True)
            print(
                json.dumps(
                    {k: v for k, v in s.items() if k not in ("market", "fills", "sent")}
                ),
                flush=True,
            )
            self.next_tick = p["tick"] + (
                1 if s["pending"] or s["stock"] or not s["ready"] else 4
            )


def token():
    if os.environ.get("SPACERACE_API_TOKEN"):
        return os.environ["SPACERACE_API_TOKEN"]
    for line in Path(".env").read_text().splitlines():
        if line.startswith("SPACERACE_API_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise ValueError("missing SPACERACE_API_TOKEN")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["scan", "run", "status"])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--replay", type=Path)
    for key, value in vars(DEFAULTS).items():
        parser.add_argument("--" + key.replace("_", "-"), type=float, default=value)
    args = parser.parse_args()
    if args.live != (args.mode == "run") or (args.replay and args.mode != "scan"):
        parser.error("activation requires run --live, replay requires scan")
    if args.replay:
        data = json.loads(args.replay.read_text())
        print(
            json.dumps(
                analyze(data.get("market", data), messages=data.get("public", [])),
                indent=2,
            )
        )
        return
    if args.mode == "status":
        print(json.dumps(status(DB), indent=2))
        return
    limits = Limits(**{key: getattr(args, key) for key in vars(DEFAULTS)})
    os.umask(0o077)
    DB.parent.mkdir(exist_ok=True)
    with DB.with_suffix(".lock").open("a") as lock, closing(API(token())) as api:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity(api)
        desk = Desk(DB, api, limits)
        with closing(desk.db):
            if not args.live:
                print(json.dumps(desk.scan(desk.session), indent=2))
                return
            desk.restore(True)
            desk.activated = True
            while True:
                try:
                    desk.session()
                except (httpx.TransportError, WebSocketException, OSError) as exc:
                    print("Disconnected", type(exc).__name__, flush=True)
                time.sleep(3)


if __name__ == "__main__":
    main()
