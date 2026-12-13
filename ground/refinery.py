"""BnL Refinery. Read-only by default. --trade enables approved local sales."""

import argparse
import fcntl
import json
import math
import os
import sqlite3
import time
from contextlib import closing
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from urllib.parse import urlencode

from websockets.sync.client import connect

from .rareearths import limit_order, positive, token
from .station import API, HOST

US = "co-36910"
WORLD = "cislunar_nea"
END = 10080
EPOCH = 12
FUELS = {"lox", "lh2", "lch4", "rp1", "xenon"}
RESUMES = {(4461, 5123, 9): 11, (5331, 6352, 11): 12}
TARGET = 50_000_000
DB = Path(".cache/refinery/ledger.sqlite")
EXPORTS = {
    "pgms",
    "refined_rare",
    "thorium_isotopes",
    "zero_g_semiconductors",
    "zero_g_biopharma",
    "zblan_fiber",
}


def quote(costs, fee, qty, cash, ceiling):
    """Whole-dollar ask. Include selling fee in the markup denominator."""
    if set(costs) != {
        "materials",
        "transport",
        "manufacturing",
        "infrastructure",
        "operations",
    } or any(v is None or not math.isfinite(v) or v < 0 for v in costs.values()):
        return None
    total = sum(costs.values())
    if not positive(qty) or total > cash or not 0 <= fee < 0.8:
        return None
    price = math.ceil(1.25 * total / (qty * (1 - 1.25 * fee)))
    return price if price <= ceiling else None


def design(modules, recipe, mult):
    """Full sunlight static sizing only. Require battery, no overdrive."""
    parts = {m["kind"]: m for m in modules}
    machine = recipe["required_module"]
    frame = "frame_shipyard" if machine == "shipyard_core" else "frame_orbital"
    base = [frame, machine, "battery_bank"]
    if not parts.keys() >= set(base + ["solar_array", "radiator"]):
        return None
    best = None
    slots = parts[frame]["slot_capacity"]
    for solar in range(1, slots - 1):
        for cooling in range(slots - 1 - solar):
            names = base + ["solar_array"] * solar + ["radiator"] * cooling

            def total(key, names=names):
                return sum(parts[n][key] for n in names)

            power = (
                total("power_gen_kw")
                - total("power_draw_kw")
                - parts[machine]["power_draw_kw"] * (recipe["energy_multiplier"] - 1)
            )
            thermal = (
                total("heat_reject_kw")
                - total("heat_gen_kw")
                - parts[machine]["heat_gen_kw"] * (recipe["heat_multiplier"] - 1)
            )
            cost = math.ceil(total("import_cost") * mult)
            if power > 0 and thermal >= 0 and (best is None or cost < best["cost"]):
                best = {
                    "cost": cost,
                    "modules": names,
                    "net_kw": power,
                    "cooling_spare_kw": thermal,
                    "mass_t": total("mass_t"),
                }
    return best


class Procurement:
    def __init__(self, book, listings):
        self.fee = book["clearing_fee_bps"] / 10000
        if not 0 <= self.fee < 0.8:
            raise ValueError("invalid fee")
        self.tick = book["tick"]
        self.services = [
            s
            for s in listings
            if s["company_id"] != US
            and s["service_kind"]
            in {
                "haulage",
                "depot_fuel",
                "refining",
                "commodity_supply",
                "power_supply",
                "launch_rideshare",
            }
            and positive(s["capacity"])
            and positive(s["unit_price"])
        ]
        orders = [
            o
            for o in book["orders"]
            if o["company_id"] != US
            and o["expires_tick"] > self.tick
            and positive(o["remaining_qty"])
            and positive(o["limit_price"])
        ]
        self.asks = sorted(
            [o for o in orders if o["side"] == "sell"], key=lambda o: o["limit_price"]
        )
        self.bids = sorted(
            [
                o
                for o in orders
                if o["side"] == "buy"
                and o["escrowed_cash"] >= o["remaining_qty"] * o["limit_price"]
            ],
            key=lambda o: -o["limit_price"],
        )
        self.reserved = [
            o
            for o in book["orders"]
            if o["company_id"] == US and o["expires_tick"] > self.tick
        ]

    def delivery_inquiries(self):
        """Budget for freight and all remaining costs. No delivery assumed."""
        fee = Decimal(str(self.fee))
        for b in self.bids:
            if b["expires_tick"] <= self.tick + 4:
                continue
            for a in self.asks:
                if (
                    a["commodity"] != b["commodity"]
                    or a["node_id"] == b["node_id"]
                    or a["company_id"] == b["company_id"]
                    or a["expires_tick"] <= self.tick + 1
                    or any(
                        o["commodity"] == b["commodity"]
                        and o["node_id"] in (a["node_id"], b["node_id"])
                        for o in self.reserved
                    )
                ):
                    continue
                qty = min(500, a["remaining_qty"], b["remaining_qty"])
                extra = Decimal(str(b["limit_price"])) * (
                    Decimal("0.8") - fee
                ) - Decimal(str(a["limit_price"])) * (1 + fee)
                budget = (extra * Decimal(str(qty))).quantize(
                    Decimal("0.01"), rounding=ROUND_FLOOR
                )
                if budget > 0:
                    yield {
                        "bid": b["id"],
                        "ask": a["id"],
                        "supplier": a["company_id"],
                        "max_extra_total": float(budget),
                        "draft": f"Can you deliver {qty:g} t of {b['commodity']} from {a['node_id']} to {b['node_id']} before tick {b['expires_tick']}? Please quote delivered cost and arrival tick. Inquiry only.",
                    }

    def source(self, item, qty, node):
        offers = []
        for a in self.asks:
            if a["commodity"] != item or a["remaining_qty"] < qty:
                continue
            carriers = (
                [None]
                if a["node_id"] == node
                else [
                    s
                    for s in self.services
                    if s["service_kind"] == "haulage"
                    and s["node_id"] == a["node_id"]
                    and s.get("destination_node") == node
                    and s["capacity"] >= qty
                ]
            )
            for carrier in carriers:
                freight = qty * carrier["unit_price"] if carrier else 0
                offers.append(
                    {
                        "supplier": a["company_id"],
                        "ask": a["id"],
                        "tonnes": qty,
                        "carrier": carrier and carrier["id"],
                        "freight": freight,
                        "landed": qty * a["limit_price"] * (1 + self.fee) + freight,
                    }
                )
        return min(offers, key=lambda o: o["landed"], default=None)


class Refinery:
    def plan(self, p, catalog):
        plans = []
        mult = next(
            (
                s["manufacturing_cost_mult"]
                for s in catalog["earth_spaceports"]
                if s["id"] == "earth_saxavord"
            ),
            None,
        )
        designs = {}
        sites = {n["id"]: n for n in catalog.get("nodes", [])}
        exports = []
        for r in catalog["recipes"]:
            for item, tonnes in r["outputs"].items():
                if item in EXPORTS and item in catalog["spot_prices_earth"]:
                    mid = tonnes * catalog["spot_prices_earth"][item]
                    exports.append(
                        {
                            "recipe": r["id"],
                            "inputs": r["inputs"],
                            "commodity": item,
                            "tonnes": tonnes,
                            "max_cost_at_mid": round(mid * 0.8, 6),
                            "max_cost_at_half_mid": round(mid * 0.4, 6),
                            "condition": "Illustrative only. Require provenance, physical return, demand curve pricing and settled spot sale.",
                        }
                    )
            if mult and not r.get("requires_co2_atmosphere"):
                designs[r["id"]] = design(catalog["modules"], r, mult)
            for b in p.bids:
                item = b["commodity"]
                if item not in r["outputs"]:
                    continue
                node = b["node_id"]
                site = sites.get(node, {})
                if r.get("requires_co2_atmosphere") and not site.get("has_atmosphere"):
                    continue
                supplies = {k: p.source(k, q, node) for k, q in r["inputs"].items()}
                landed = (
                    sum(s["landed"] for s in supplies.values())
                    if all(supplies.values())
                    else None
                )
                gross = min(r["outputs"][item], b["remaining_qty"]) * b["limit_price"]
                ceiling = gross * (0.8 - p.fee)
                plans.append(
                    {
                        "recipe": r["id"],
                        "node": node,
                        "collision_risk_pct": site.get("collision_risk_pct"),
                        "bid": b["id"],
                        "inputs": r["inputs"],
                        "sources": supplies,
                        "landed": landed,
                        "all_in_before_sale_fee": ceiling,
                        "remaining_cost_ceiling": None
                        if landed is None
                        else ceiling - landed,
                        "condition": "Nominal batch only. Verify site, warmup, custody, processing, deployment, wear and expiry.",
                    }
                )
        return {
            "batches": plans,
            "solar_designs_before_delivery": designs,
            "export_screens": exports,
        }


class Sales:
    def review(self, p, cash):
        proposals = []
        for b in p.bids:
            item, node = b["commodity"], b["node_id"]
            if b["expires_tick"] <= p.tick + 4 or any(
                o["commodity"] == item and o["node_id"] == node for o in p.reserved
            ):
                continue
            for a in p.asks:
                if (
                    a["commodity"] != item
                    or a["node_id"] != node
                    or a["company_id"] == b["company_id"]
                    or a["expires_tick"] <= p.tick + 1
                ):
                    continue
                qty = min(500, a["remaining_qty"], b["remaining_qty"])
                buy = qty * a["limit_price"] * (1 + p.fee)
                # Existing local book only. No production, custody transfer service or launch.
                costs = {
                    "materials": buy,
                    "transport": 0,
                    "manufacturing": 0,
                    "infrastructure": 0,
                    "operations": 0,
                }
                price = quote(costs, p.fee, qty, cash, b["limit_price"])
                if price is None:
                    continue
                competing = min(
                    (
                        o["limit_price"]
                        for o in p.asks
                        if o["node_id"] == node
                        and o["commodity"] == item
                        and o["id"] != a["id"]
                    ),
                    default=b["limit_price"],
                )
                listing = max(price, min(competing, b["limit_price"]))
                proposals.append(
                    {
                        "buyer": b["company_id"],
                        "ask": a["id"],
                        "bid": b["id"],
                        "node": node,
                        "commodity": item,
                        "tonnes": qty,
                        "expires": b["expires_tick"],
                        "floor": price,
                        "listing": listing,
                        "projected_net": qty * listing * (1 - p.fee) - buy,
                        "condition": "Recheck both legs and desk reservations. Batch fills not guaranteed.",
                    }
                )
        return sorted(proposals, key=lambda x: -x["projected_net"])


def fuel_supply(p):
    """Same-node price floor before storage, losses, freight or operations."""
    fee = Decimal(str(p.fee))
    for ask in p.asks:
        if ask["commodity"] in FUELS:
            cost = Decimal(str(ask["limit_price"])) * (1 + fee)
            yield {
                "ask": ask["id"],
                "supplier": ask["company_id"],
                "commodity": ask["commodity"],
                "node": ask["node_id"],
                "tonnes": ask["remaining_qty"],
                "minimum_local_resale": math.ceil(cost / (Decimal(".8") - fee)),
            }


def fuel_limits(p, cat):
    """Screen Earth sourcing. Neither a depot nor an Earth pad proves orbital stock."""
    port = next((s for s in cat["earth_spaceports"] if s["id"] == "earth_saxavord"), {})
    spread = cat.get("economy", {}).get("market", {}).get("bid_ask_spread")
    for b in p.bids:
        item = b["commodity"]
        if item not in FUELS:
            continue
        qty = min(500, b["remaining_qty"])
        cap = Decimal(str(b["limit_price"])) * (Decimal(".8") - Decimal(str(p.fee)))
        row = {
            "bid": b["id"],
            "commodity": item,
            "node": b["node_id"],
            "tonnes": qty,
            "max_cost_per_t": float(cap),
            "max_total_before_sale_fee": float(
                (cap * Decimal(str(qty))).quantize(Decimal(".01"), rounding=ROUND_FLOOR)
            ),
            "stock_backed": False,
        }
        mid = cat["spot_prices_earth"].get(item)
        if (
            item != "xenon"
            and positive(mid)
            and spread is not None
            and positive(port.get("propellant_cost_mult"))
        ):
            impact = 0.00026 * qty
            price = (
                mid
                * (1 + spread / 2)
                * port["propellant_cost_mult"]
                * math.expm1(impact)
                / impact
            )
            row["earth_estimate_per_t"] = math.ceil(price * 100) / 100
            row["max_delivery_and_operations_per_t"] = (
                math.floor((float(cap) - price) * 100) / 100
            )
        yield row


def report(data, me):
    book = data["market/orderbook"]
    p = Procurement(book, data["p2p/listings"]["listings"])
    cat = data["catalog"]
    rfps = data["rfps"]
    comms = data["comms"]
    leads = [
        m
        for m in comms["messages"]
        if m["sender_id"] != US
        and (
            m.get("recipient_id") == US
            or any(
                word in f"{m.get('topic')} {m.get('body')}".lower()
                for word in (
                    *FUELS,
                    "rp-1",
                    "fuel",
                    "oxygen",
                    "hydrogen",
                    "methane",
                    "kerosene",
                    "propellant",
                    "rare",
                    "refin",
                    "metal",
                    "silicon",
                    "haul",
                    "avionic",
                    "parts",
                    "zblan",
                    "water",
                    "processor",
                    "shipyard",
                    "biopharma",
                    "semiconductor",
                )
            )
        )
    ]
    return dict(
        tick=p.tick,
        cash=me["cash_usd"],
        company_nev=me["net_economic_value"],
        funded_bids=p.bids,
        fuel=list(fuel_limits(p, cat)),
        fuel_supply=list(fuel_supply(p)),
        delivery_inquiries=list(p.delivery_inquiries()),
        # Maximum local purchase price per tonne, before the buyer fee.
        purchase_limits={
            b["id"]: math.floor(b["limit_price"] * (0.8 - p.fee) / (1 + p.fee) * 100)
            / 100
            for b in p.bids
        },
        asks=p.asks,
        services=p.services,
        company_orders_excluded=p.reserved,
        utilities=[
            u
            for u in rfps["public_utilities"]
            if u["company_id"] != US and u["tariff"]["public_access"]
        ],
        rfps=[
            r
            for r in rfps["rfps"]
            if r["release_tick"] <= p.tick < r["bid_deadline_tick"]
            and not r.get("my_bid")
            and not r.get("winners")
        ],
        leads=leads,
        contracts=data["p2p/contracts"]["contracts"],
        recent_trades=book["recent_trades"],
        earth_mid_only={
            k: v for k, v in cat["spot_prices_earth"].items() if k in EXPORTS
        },
        sectors=cat["macro_economy"]["sectors"],
        opportunities=Sales().review(p, me["cash_usd"]),
        **Refinery().plan(p, cat),
    )


def ledger(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS transactions(
        receipt TEXT PRIMARY KEY NOT NULL, revenue REAL NOT NULL CHECK(revenue>=0),
        expense REAL NOT NULL CHECK(expense>=0), commodity TEXT, inventory_delta REAL,
        produced_t REAL, customer TEXT);
    CREATE TABLE IF NOT EXISTS cycles(tick INTEGER PRIMARY KEY,seq INTEGER,report TEXT, observed TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS lots(node TEXT,item TEXT,qty REAL,cost REAL,PRIMARY KEY(node,item));
    CREATE TABLE IF NOT EXISTS orders(name TEXT PRIMARY KEY, seq INTEGER,plan TEXT,status TEXT);
    CREATE TABLE IF NOT EXISTS stopped(reason TEXT PRIMARY KEY);
    """)
    revenue, expense = db.execute(
        "select coalesce(sum(revenue),0),coalesce(sum(expense),0) from transactions"
    ).fetchone()
    inventory = dict(
        db.execute(
            "select commodity,sum(inventory_delta) from transactions group by commodity having sum(inventory_delta)!=0"
        )
    )
    production = dict(
        db.execute(
            "select commodity,sum(produced_t) from transactions group by commodity having sum(produced_t)>0"
        )
    )
    customers = [
        row[0]
        for row in db.execute(
            "select distinct customer from transactions where revenue>0 and customer is not null"
        )
    ]
    return {
        "revenue": revenue,
        "expenditure": expense,
        "profit": revenue - expense,
        "target": TARGET,
        "approved_budget": 0,
        "progress_pct": 100 * (revenue - expense) / TARGET,
        "inventory": inventory,
        "production_t": production,
        "capacity_t_per_tick": 0,
        "active_customers": customers,
    }


def buyer_quotes(trades, result, bps):
    """Indicative prices for previously observed buyers, never standing bids."""
    groups = {}
    for t in trades.values():
        if not all(positive(t.get(k)) for k in ("price", "quantity", "tick")) or US in (
            t.get("buyer_id"),
            t.get("seller_id"),
        ):
            continue
        key = (t["buyer_id"], t["node_id"], t["commodity"])
        groups.setdefault(key, []).append(t)
    fee = Decimal(str(bps)) / 10000
    for (buyer, node, item), fills in groups.items():
        if any(
            o["node_id"] == node and o["commodity"] == item
            for o in result["company_orders_excluded"]
        ):
            continue
        latest = max(fills, key=lambda t: t["tick"])
        rivals = [
            o["limit_price"]
            for o in result["asks"]
            if o["node_id"] == node and o["commodity"] == item
        ]
        price = math.floor(min([latest["price"], *rivals])) - 1
        if price <= 0:
            continue
        limit = (price * (Decimal(".8") - fee) / (1 + fee)).quantize(
            Decimal(".01"), rounding=ROUND_FLOOR
        )
        yield {
            "buyer": buyer,
            "node": node,
            "commodity": item,
            "last_tick": latest["tick"],
            "observed_t": round(sum(t["quantity"] for t in fills), 6),
            "indicative_price": price,
            "max_delivered_ask": float(limit),
            "buyer_draft": f"Would you buy {item} at {node} for ${price}/t? Please confirm tonnes and deadline. Subject to sourcing, no stock reserved.",
        }


def seller_history(db, result, bps):
    """Newest observed fill per supplier at a demanded node, within this epoch."""
    buyers = {}
    for bid in result["funded_bids"]:
        buyers.setdefault((bid["commodity"], bid["node_id"]), set()).add(
            bid["company_id"]
        )
    seen = {}

    trades = {}

    def record(trade):
        if trade.get("id") and trade.get("buyer_id") and trade.get("seller_id"):
            trades[trade["id"]] = trade
        key = trade.get("commodity"), trade.get("node_id")
        seller = trade.get("seller_id")
        if (
            seller
            and seller != US
            and buyers.get(key, set()) - {seller}
            and positive(trade.get("price"))
            and positive(trade.get("tick"))
            and trade["tick"] > seen.get((key, seller), {}).get("tick", 0)
        ):
            seen[key, seller] = trade

    for trade in result["recent_trades"]:
        record(trade)
    for (raw,) in db.execute(
        "select json_extract(report,'$.recent_trades') from cycles where json_extract(report,'$.epoch')=?",
        (result["epoch"],),
    ):
        for trade in json.loads(raw or "[]"):
            record(trade)
    result["buyer_quotes"] = list(buyer_quotes(trades, result, bps))
    return sorted(seen.values(), key=lambda t: -t["tick"])


def continuous_book(prior, book):
    """Require two independent sellers' same orders across a server restart."""
    fields = (
        "id",
        "company_id",
        "created_tick",
        "expires_tick",
        "commodity",
        "node_id",
        "limit_price",
        "side",
    )
    previous = {
        tuple(o[k] for k in fields)
        for o in prior.get("asks", [])
        if all(k in o for k in fields)
    }
    return (
        len(
            {
                o["company_id"]
                for o in book["orders"]
                if tuple(o.get(k) for k in fields) in previous
                and o["expires_tick"] > book["tick"]
            }
        )
        >= 2
    )


def cycle(db, get, hello):
    balances = ledger(db)

    def stop(reason):
        db.execute("insert or ignore into stopped values(?)", (reason,))
        return dict(status="stop", reason=reason, **balances)

    stopped = db.execute("select reason from stopped").fetchone()
    # Only an explicitly authorized checkpoint can resume. Clear its latch
    # atomically with the first fresh snapshot from the next epoch.
    checkpoint = db.execute(
        "select tick,seq,report from cycles order by tick desc limit 1"
    ).fetchone()
    prior = json.loads(checkpoint[2]) if checkpoint else {}
    transition = (
        RESUMES.get((*checkpoint[:2], prior.get("epoch"))) if checkpoint else None
    )
    resuming = (
        stopped == ("stream identity, horizon or continuity changed",)
        and checkpoint is not None
        and transition is not None
        and prior.get("company") == US
        and prior.get("world") == WORLD
        and db.execute("select count(*) from stopped").fetchone()[0] == 1
    )
    restart_latch = (
        stopped == ("stream identity, horizon or continuity changed",)
        and checkpoint is not None
        and checkpoint[:2] == (6373, 7905)
        and prior.get("epoch") == 12
        and db.execute("select count(*) from stopped").fetchone()[0] == 1
    )
    if stopped and not resuming and not restart_latch:
        return stop(stopped[0])
    expected = transition if resuming else prior.get("epoch", EPOCH)
    if balances["profit"] >= TARGET:
        return stop("target reached")
    h = get("/v1/health")
    e = get("/v1/event")
    me = get("/v1/company/whoami")
    if (
        me["company_id"] != US
        or me["home_spaceport_id"] != "earth_saxavord"
        or h["world_id"] != WORLD
        or e["date"] != "December 12, 2026"
        or any(d["default_match_ticks"] != END or d["tick"] >= END for d in (h, e))
    ):
        return stop("match ended or identity changed")
    stream = hello()
    prev = checkpoint[:2] if checkpoint else (4331, 4990)
    restart = (
        not resuming
        and prior.get("epoch", 0) >= 12
        and prior.get("company") == US
        and prior.get("world") == WORLD
        and stream["stream_epoch"] == expected + 1
        and stream["current_tick"] > prev[0]
        and stream["latest_seq"] > prev[1]
        and not db.execute("select 1 from orders where status='pending'").fetchone()
    )
    if restart_latch and not restart:
        return stop(stopped[0])
    if (
        stream["company_id"] != US
        or (stream["stream_epoch"] != expected and not restart)
        or stream["current_tick"] < prev[0]
        or stream["latest_seq"] < prev[1]
        or stream["current_tick"] >= END
    ):
        return stop("stream identity, horizon or continuity changed")
    if h["paused"] or e["paused"]:
        return dict(status="paused", **balances)
    data = {
        p: get("/v1/" + p)
        for p in (
            "catalog",
            "comms",
            "p2p/listings",
            "p2p/contracts",
            "rfps",
            "market/orderbook",
        )
    }
    ticks = [
        stream["current_tick"],
        h["tick"],
        e["tick"],
        me["tick"],
        *(r["tick"] for r in data.values()),
    ]
    if data["catalog"]["meta"]["id"] != WORLD or max(ticks) >= END:
        return stop("catalog changed or match ended")
    if h["status"] != "ok" or max(ticks) - min(ticks) > 8 or min(ticks) < prev[0]:
        return dict(status="stale", **balances)
    if restart:
        if not continuous_book(prior, data["market/orderbook"]):
            return stop("match continuity not verified")
        expected = stream["stream_epoch"]
    result = dict(
        status="read-only",
        company=US,
        world=WORLD,
        epoch=expected,
        seq=stream["latest_seq"],
        **balances,
        **report(data, me),
    )
    result["seller_history"] = seller_history(
        db, result, data["market/orderbook"]["clearing_fee_bps"]
    )
    result["unobserved_ticks"] = {
        k: max(0, data[k]["min_available_tick"] - prev[0] - 1)
        for k in ("comms", "market/orderbook")
    }
    if resuming or restart_latch:
        db.execute("delete from stopped where reason=?", stopped)
    if resuming or restart:
        result["resumed_from_epoch"] = prior["epoch"]
    db.execute(
        "insert or replace into cycles(tick,seq,report) values(?,?,?)",
        (result["tick"], stream["latest_seq"], json.dumps(result, allow_nan=False)),
    )
    return result


def dashboard(r):
    lines = [
        "# BnL Refinery",
        f"{r['status']} · Tick {r.get('tick', '—')} · {US} · {WORLD} · Epoch {r.get('epoch', EPOCH)}",
        f"**Realized profit ${r['profit']:,.2f} / ${TARGET:,} ({r['progress_pct']:.4f}%)**",
        f"Revenue ${r['revenue']:,.2f} · Expenditure ${r['expenditure']:,.2f} · Approved budget ${r['approved_budget']:,}",
        f"Inventory (t) `{r['inventory']}` · Produced (t) `{r['production_t']}` · Capacity {r['capacity_t_per_tick']} t/tick",
        f"Active customers {len(r['active_customers'])} · Opportunities {len(r.get('opportunities', []))}",
    ]
    if r["status"] not in {"read-only", "trading", "pending"}:
        return "\n\n".join(lines + [r.get("reason", "Market review suspended.")])
    if r["fuel"]:
        lines.append("## Fuel demand · no verified deliverable stock")
        for fuel in r["fuel"]:
            lines.append(
                f"- {fuel['commodity']} at {fuel['node']} · {fuel['tonnes']:g} t · maximum cost before sale fee ${fuel['max_total_before_sale_fee']:,.2f}"
            )
            if "max_delivery_and_operations_per_t" in fuel:
                lines.append(
                    f"Estimated SaxaVord purchase ${fuel['earth_estimate_per_t']:,.2f}/t leaves ${fuel['max_delivery_and_operations_per_t']:,.2f}/t for delivery and all other costs."
                )
    if r["fuel_supply"]:
        lines.append(
            "## Fuel asks · minimum resale before storage, losses and delivery"
        )
        for offer in r["fuel_supply"]:
            lines.append(
                f"- {offer['supplier']} · {offer['tonnes']:g} t {offer['commodity']} at {offer['node']} · resale floor ${offer['minimum_local_resale']:,}/t"
            )
    lines.append("## Projected trades")
    for o in r["opportunities"]:
        lines.append(
            f"- {o['commodity']} at {o['node']} · {o['tonnes']:g} t at ${o['listing']:,.2f}/t · projected net ${o['projected_net']:,.2f}"
        )
    if not r["opportunities"]:
        lines.append("No verified local spread clears 25% after fees.")
    lines.append("## Funded demand")
    lines.append(
        "Purchase limits assume local resale, both clearing fees and zero additional costs."
    )
    for b in r["funded_bids"]:
        lines.append(
            f"- {b['company_id']} · {b['commodity']} at {b['node_id']} · {b['remaining_qty']:g} t at ${b['limit_price']:,.2f}/t · buy up to ${r['purchase_limits'][b['id']]:,.2f}/t · expires tick {b['expires_tick']}"
        )
    if r["delivery_inquiries"] or r["seller_history"]:
        lines.append("## Supplier leads · availability unconfirmed")
    for route in r["delivery_inquiries"]:
        lines.append(
            f"- {route['supplier']} · {route['ask']} to {route['bid']} · all remaining costs capped at ${route['max_extra_total']:,.2f} total · unsent draft in JSON"
        )
    for t in r["seller_history"]:
        lines.append(
            f"- {t['seller_id']} sold {t['commodity']} at {t['node_id']} for ${t['price']:,.2f}/t at tick {t['tick']}"
        )
    lines.append(
        f"Messages flagged {len(r['leads'])} · Company contracts {len(r['contracts'])} · Recent trades {len(r['recent_trades'])}"
    )
    lines.append(
        f"History gaps in ticks `{r['unobserved_ticks']}`. [Detailed snapshot](dashboard.json)"
    )
    return "\n\n".join(lines) + "\n"


BUDGET = 100_000
# Protect the full Satellite and RareEarths desk limits.
RESERVED = 600_000 + 250_000
PRODUCTS = {"lox", "structural_parts"}


def stock(db):
    return {
        (n, c): (q, cost)
        for n, c, q, cost in db.execute(
            "select node,item,qty,cost from lots where qty>0"
        )
    }


def order_plan(state, book, lots, assigned):
    p = Procurement(book, [])
    if state.get("epoch", 0) < EPOCH or p.tick >= END - 6 or p.fee != 0.005:
        return None
    for b in sorted(p.bids, key=lambda b: b["commodity"] != "lox"):
        item, node = b["commodity"], b["node_id"]
        if (
            item not in PRODUCTS
            or b["id"] in assigned
            or b["company_id"] == "co-40217"
            or b["expires_tick"] <= p.tick + 4
        ):
            continue
        if any(o["node_id"] == node and o["commodity"] == item for o in p.reserved):
            continue
        if lots:
            qty, cost = lots.get((node, item), (0, 0))
            if not qty or b["limit_price"] * (0.8 - p.fee) < cost / qty:
                continue
            amount = min(qty, b["remaining_qty"], 500)
            return {
                "key": "sell-" + b["id"] + "-" + str(p.tick),
                "action": limit_order("sell", b, amount),
                "fee": p.fee,
            }
        remaining = min(BUDGET - state["expenditure"], state["cash"] - RESERVED)
        if remaining <= 0:
            continue
        for a in p.asks:
            if (
                a["node_id"] != node
                or a["commodity"] != item
                or a["company_id"] in {b["company_id"], "co-40217"}
                or a["expires_tick"] <= p.tick + 1
                or a["id"] in assigned
            ):
                continue
            cost = a["limit_price"] * (1 + p.fee)
            if cost > b["limit_price"] * (0.8 - p.fee):
                continue
            # Also cap the face value of each sale at the mandate.
            qty = (
                math.floor(
                    1000
                    * min(
                        500,
                        remaining / (cost + b["limit_price"] * p.fee),
                        BUDGET / b["limit_price"],
                        a["remaining_qty"],
                        b["remaining_qty"],
                    )
                )
                / 1000
            )
            if qty > 0:
                return {
                    "key": "buy-" + a["id"] + "-" + b["id"],
                    "action": limit_order("buy", a, qty),
                    "fee": p.fee,
                }
    return None


def record_fills(db, plan, fills):
    action = plan["action"]
    node, item = action["node_id"], action["commodity"]
    buy = action["side"] == "buy"
    total = 0
    for t in fills:
        if db.execute(
            "select 1 from transactions where receipt=?", (t["id"],)
        ).fetchone():
            continue
        q, price = t["quantity"], t["price"]
        if not positive(q) or not positive(price):
            raise ValueError("invalid fill")
        total += q
        if (
            total > action["quantity"] + 1e-9
            or t["node_id"] != node
            or t["commodity"] != item
            or t["buyer_id" if buy else "seller_id"] != US
            or t["seller_id" if buy else "buyer_id"] in {US, "co-40217"}
            or (price > action["limit_price"] if buy else price < action["limit_price"])
        ):
            raise ValueError("unattributed order fill")
        held, basis = stock(db).get((node, item), (0, 0))
        if not buy and q > held:
            raise ValueError("sale exceeds refinery stock")
        gross = q * price
        expense = gross * plan["fee"] + (gross if buy else 0)
        left = held + q if buy else held - q
        value = basis + expense if buy else basis * left / held
        db.execute(
            "insert or replace into lots values(?,?,?,?)", (node, item, left, value)
        )
        db.execute(
            "insert into transactions values(?,?,?,?,?,?,?)",
            (
                t["id"],
                0 if buy else gross,
                expense,
                item,
                q if buy else -q,
                0,
                None if buy else t["buyer_id"],
            ),
        )


def send_once(db, plan, seq, post):
    if db.execute("select 1 from orders where status='pending'").fetchone():
        return "pending"
    with db:
        if not db.execute(
            "insert or ignore into orders values(?,?,?,'pending')",
            (plan["key"], seq, json.dumps(plan)),
        ).rowcount:
            return "duplicate"
    post(
        "/v1/company/actions",
        {
            "actions": [plan["action"]],
            "idempotency_key": "bnl-refinery-"
            + str(plan.get("epoch", EPOCH))
            + "-"
            + plan["key"],
        },
    )
    return "pending"


def recover_order(db, page):
    row = db.execute(
        "select name,seq,plan from orders where status='pending'"
    ).fetchone()
    if not row:
        return "clear"
    name, seq, raw = row
    if (
        page["company_id"] != US
        or page.get("has_more")
        or page["min_available_seq"] > seq + 1
    ):
        return "pending"
    packets = [p for p in page["packets"] if p.get("seq", seq + 1) > seq]
    receipts = [
        p
        for p in packets
        if p["kind"] == "action_receipt"
        and str(p["data"].get("created_id")).startswith("ord-")
    ]
    if len(receipts) != 1 or not receipts[0]["data"]["ok"]:
        return "pending"
    tick = receipts[0]["tick"]
    if page["current_tick"] <= tick + 1:
        return "pending"
    fills = [
        p["data"]
        for p in packets
        if p["kind"] == "order_fill" and tick <= p["tick"] <= tick + 1
    ]
    with db:
        record_fills(db, json.loads(raw), fills)
        db.execute("update orders set status='settled' where name=?", (name,))
    return "settled"


def assignments(tick, board=None):
    if board is None:
        board = json.loads(Path(".cache/orchestrator/latest.json").read_text())
    if board.get("company") != US or not -1 <= tick - board["tick"] <= 64:
        return None
    return {
        k for k, v in board["opportunities"].items() if v.get("owner") != "Refinery"
    }


def operate(db, r, get, post, hello, exit_only=False):
    page = get("/v1/company/stream?after_seq=0&limit=1000")
    if page["company_id"] != US or abs(page["current_tick"] - r["tick"]) > 4:
        return "stale"
    r["inbox"] = [
        p["data"]
        for p in page["packets"]
        if p["kind"] == "dm_received"
        and p["data"].get("recipient_id") == US
        and p["data"].get("sender_id") != US
    ]
    outcome = recover_order(db, page)
    if outcome == "pending":
        return outcome
    r.update(ledger(db))
    r["approved_budget"] = BUDGET
    if r["profit"] >= TARGET or r["epoch"] < EPOCH:
        return "hold"
    if not r["funded_bids"]:
        return "hold"
    assigned = assignments(r["tick"])
    if assigned is None:
        return "hold"
    if any(
        c.get("status") in {"proposed", "active", "accepted"}
        and c.get("terms", {}).get("commodity") in PRODUCTS
        for c in r["contracts"]
    ):
        return "hold"
    book = get("/v1/market/orderbook")
    plan = order_plan(r, book, stock(db), assigned)
    if not plan or (exit_only and plan["action"]["side"] != "sell"):
        return "hold"
    me = get("/v1/company/whoami")
    h = get("/v1/health")
    stream = hello()
    if (
        me["company_id"] != US
        or me["home_spaceport_id"] != "earth_saxavord"
        or (plan["action"]["side"] == "buy" and me["cash_usd"] < r["cash"])
        or h["world_id"] != WORLD
        or h["paused"]
        or h["status"] != "ok"
        or stream["stream_epoch"] != r["epoch"]
        or stream["company_id"] != US
        or not book["tick"] <= stream["current_tick"] <= min(book["tick"] + 1, END - 6)
    ):
        return "hold"
    plan["epoch"] = r["epoch"]
    result = send_once(db, plan, stream["latest_seq"], post)
    if result == "pending":
        for _ in range(10):
            time.sleep(1)
            page = get(f"/v1/company/stream?after_seq={stream['latest_seq']}&limit=200")
            result = recover_order(db, page)
            if result != "pending":
                break
        r.update(ledger(db))
        r["approved_budget"] = BUDGET
        if result == "settled" and plan["action"]["side"] == "buy" and stock(db):
            # Never sell on queue acceptance. Revalidate the full match, buyer
            # escrow and local stock after the purchase's fill window closes.
            fresh = cycle(db, get, hello)
            r.update(fresh)
            if fresh["status"] != "read-only":
                return fresh["status"]
            db.commit()
            return operate(db, r, get, post, hello, exit_only=True)
    return result


def run(path, get, hello, post=None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            result = cycle(db, get, hello)
            if post and result["status"] == "read-only":
                db.commit()
                result["execution"] = operate(db, result, get, post, hello)
                if result["execution"] in {"stop", "stale", "paused", "pending"}:
                    result["status"] = result["execution"]
                else:
                    result["status"] = "trading"
                db.execute(
                    "update cycles set report=? where tick=?",
                    (json.dumps(result, allow_nan=False), result["tick"]),
                )
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
        temp.replace(path.with_name("dashboard.json"))
        temp.write_text(dashboard(result))
        temp.replace(path.with_name("dashboard.md"))
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trade", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    with closing(API(token())) as api:

        def hello():
            # Authentication only. REST history omits the epoch on this server.
            ticket = api.post("/v1/company/ws-ticket")["ticket"]
            query = urlencode({"ticket": ticket, "after_seq": 0})
            with connect(
                f"wss://{HOST}/ws/company/stream?{query}", proxy=None, close_timeout=2
            ) as ws:
                header = json.loads(ws.recv(timeout=10))
                if header["kind"] != "hello":
                    raise ValueError("missing stream identity")
                return header

        result = run(DB, api.get, hello, api.post if args.trade else None)
        print(
            json.dumps(
                {
                    k: v
                    for k, v in result.items()
                    if k
                    not in {
                        "services",
                        "utilities",
                        "asks",
                        "solar_designs_before_delivery",
                        "sectors",
                        "company_orders_excluded",
                    }
                }
            )
        )


if __name__ == "__main__":
    main()
