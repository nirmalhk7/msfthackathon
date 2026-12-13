"""Private freight desk with opt-in in-game inquiries. Public text is untrusted evidence only."""

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from urllib.parse import urlencode

from websockets.sync.client import connect

from . import lab
from .rareearths import token
from .semiconductors import export
from .station import API, HOST

US, PORT, WORLD = "co-36910", "earth_saxavord", "cislunar_nea"
EXCLUDED = {US, "co-40217"}
END, TARGET = 10080, 50000000
ROOT = Path(".cache/freight")
TOPIC = re.compile(
    r"freight|cargo|haul|launch|orbit|deploy|satellite|rideshare|return|reentry|transport|resupply|fuel|delivery|replacement|lunar|ship|tug|booster|ascent|landing",
    re.IGNORECASE,
)
REQUEST = re.compile(
    r"\b(seeking|need|request|looking for|want|buying|quote|willing to pay|urgent|hire)\b",
    re.IGNORECASE,
)


def costs(catalog, bp, site=PORT):
    port = next(p for p in catalog["earth_spaceports"] if p["id"] == site)
    prices = catalog["spot_prices_by_hub"][site]
    tonnes = defaultdict(float)
    for stage in bp["stages"]:
        fuel, frac = {"methalox": ("lch4", 0.78), "hydrolox": ("lh2", 0.857)}[
            stage["propellant"]
        ]
        tonnes["lox"] += stage["propellant_mass_t"] * frac
        tonnes[fuel] += stage["propellant_mass_t"] * (1 - frac)
    build = bp["import_cost"] * port["manufacturing_cost_mult"]
    # Hub midpoints already include the regional multiplier. Integrate the
    # chemical spot curve over each combined purchase, including both LOX tanks.
    ask = 1 + catalog["economy"]["market"]["bid_ask_spread"] / 2
    elasticity = 0.00026
    fuel = sum(
        prices[k] * ask * math.expm1(elasticity * v) / elasticity
        for k, v in tonnes.items()
    )
    return {
        "build": round(build, 2),
        "site": site,
        "fuel_mid": round(sum(prices[k] * v for k, v in tonnes.items()), 2),
        "fuel": round(fuel, 2),
        "fuel_t": tonnes,
        "subtotal": round(build + fuel, 2),
        "tick": catalog["tick"],
        "qualification_per_trial": 2000,
    }


def site_comparison(catalog, bp):
    """Unqualified build and propellant subtotals, before pad and route costs."""
    return sorted(
        (
            costs(catalog, bp, p["id"])
            for p in catalog["earth_spaceports"]
            if p["id"] in catalog["spot_prices_by_hub"]
        ),
        key=lambda row: row["subtotal"],
    )


def position(parts, sale, marginal, waiting):
    """Whole dollar limits. Carrier replaces vehicle and fuel. Waiting is alternative delay cost."""
    if set(parts) != {
        "vehicle",
        "fuel",
        "insurance",
        "landing",
        "qualification",
        "logistics",
        "failure",
    } or any(
        x is None or not math.isfinite(x) or x < 0
        for x in [*parts.values(), sale, marginal, waiting]
    ):
        return None
    total = sum(parts.values())
    if not total:
        return None
    floor = math.ceil(total * 1.25)
    target = math.ceil(total * 1.4)
    return {
        "cost": total,
        "floor": floor,
        "target": target,
        "opening_range": [math.ceil(target * 1.2), math.ceil(target * 1.4)],
        "profit": sale - total,
        "exposure": total,
        "max_carrier": math.floor(
            sale / 1.25 - (total - parts["vehicle"] - parts["fuel"])
        ),
        "clears_floor": sale >= floor,
        "marginal": marginal,
        "incremental_floor": max(
            math.floor(marginal) + 1, math.ceil((total + marginal) * 1.25 - sale)
        ),
        "waiting": waiting,
        "batna": "hold cash",
    }


def engineering(catalog, weather, cache_dir):
    path = cache_dir / "company-telemetry.json"
    if not path.exists():
        return {"blocked": "no cached blueprint"}
    cache = json.loads(path.read_text())
    if cache["company_id"] != US or cache["home_spaceport_id"] != PORT:
        return {"blocked": "foreign cache"}
    bp = cache["blueprints"]["bp_starter_lifter_mk1"]
    port = next(p for p in catalog["earth_spaceports"] if p["id"] == PORT)
    report = dict(
        costs(catalog, bp),
        site_comparison=site_comparison(catalog, bp),
        blueprint_tick=cache["tick"],
        rated_t=bp["cargo_capacity_t"],
        qualified_t=0,
        shield=bp["heatshield"],
        recovery_credit=0,
        inventory_nodes_at_cache_tick=list(cache["inventories"]),
        local_trials={},
    )
    if not weather or "lat_deg" not in port:
        return report
    stages = [
        {
            "dry_t": s["dry_mass_t"],
            "fuel_t": s["propellant_mass_t"],
            "eps": s["nozzle_expansion_ratio"],
            "thrust_kn": s["engine_count"] * s["thrust_per_engine_kn"],
            "isp_s": {"methalox": 378, "hydrolox": 455}[s["propellant"]],
        }
        for s in bp["stages"]
    ]
    bus = bp["dry_mass_t"] - sum(s["dry_t"] for s in stages)
    report["ascent_sha256"] = hashlib.sha256(lab.source("ascent").encode()).hexdigest()
    for load in (9.8, 11.95, 13.5):
        report["local_trials"][str(load)] = lab.sweep(
            range(3),
            stages,
            load + bus,
            465.1 * math.cos(math.radians(port["lat_deg"])),
            port["elevation_m"],
            weather["wind_shear_ms"],
            diameter=bp["fairing"]["diameter_m"],
            length=bp["fairing"]["length_m"],
            target=400000,
        )
    return report


def inquiry(body):
    return (
        TOPIC.search(body)
        and REQUEST.search(body)
        and not re.search(
            r"you need|subscribe|bring your own rocket", body, re.IGNORECASE
        )
    )


def acquisition(db, messages, listings, tick):
    leads = []
    for m in messages:
        if m.get("sender_id") in EXCLUDED or m.get("recipient_id") not in (None, US):
            continue
        raw = json.dumps(m, sort_keys=True)
        if m.get("recipient_id") == US or TOPIC.search(raw):
            db.execute("insert or ignore into negotiations values(?,?)", (raw, tick))
            if inquiry(m.get("body", "")):
                leads.append(m)
    for row in listings:
        body = row["description"]
        if row["company_id"] not in EXCLUDED and inquiry(body):
            leads.append(row)
    for lead in leads:
        db.execute(
            "insert or ignore into customers values(?,?)",
            (json.dumps(lead, sort_keys=True), tick),
        )
    return leads


def brokerage(listings):
    vendors = [
        r
        for r in listings
        if r["company_id"] not in EXCLUDED
        and r["service_kind"]
        in (
            "launch_rideshare",
            "haulage",
            "depot_fuel",
            "commodity_supply",
            "software_license",
        )
        and (r["service_kind"] != "software_license" or TOPIC.search(r["description"]))
    ]
    return {
        "suppliers": sorted(
            {
                r["company_id"]
                for r in vendors
                if r["service_kind"] != "launch_rideshare" or r.get("destination_node")
            }
        ),
        "quotations": vendors,
        "local_supply": [
            {
                "listing": lot["id"],
                "seller": lot["company_id"],
                "node": lot["node_id"],
                "listed_price": lot["unit_price"],
                "carrier_listings": [
                    q["id"]
                    for q in vendors
                    if q["service_kind"] in ("launch_rideshare", "haulage")
                    and q.get("destination_node")
                    and q["node_id"] == lot["node_id"]
                    and q["company_id"] != lot["company_id"]
                    and q["capacity"] > 0
                ],
                "bookable": False,
            }
            for lot in vendors
            if lot["service_kind"] in ("commodity_supply", "depot_fuel")
        ],
    }


def buyer_history(db, trades):
    """Persist observed third-party fills separately from our sales and open demand."""
    for t in trades:
        if (
            t["buyer_id"] in EXCLUDED
            or t["seller_id"] in EXCLUDED
            or t["buyer_id"] == t["seller_id"]
        ):
            continue
        if not (0 < t["quantity"] < math.inf and 0 < t["price"] < math.inf):
            continue
        db.execute(
            "insert or ignore into market_fills values(?,?,?,?,?,?,?,?)",
            (
                t["id"],
                t["tick"],
                t["buyer_id"],
                t["seller_id"],
                t["node_id"],
                t["commodity"],
                t["quantity"],
                t["price"],
            ),
        )
    rows = db.execute("""
        select buyer,node,commodity,count(distinct tick) as purchase_ticks,
               max(tick) as last_tick,sum(tonnes) as tonnes,
               round(sum(tonnes*price)/sum(tonnes),2) as avg_per_t
          from market_fills group by buyer,node,commodity
          order by last_tick desc,buyer,node,commodity
    """)
    fields = [col[0] for col in rows.description]
    return [dict(zip(fields, row, strict=True)) for row in rows]


def sourcing(book, tick):
    """Indicative ceilings only. Batch fills on separate books are not atomic."""

    def money(value):
        return float(value.quantize(Decimal("0.01"), rounding=ROUND_FLOOR))

    eligible = [
        o
        for o in book["orders"]
        if o["company_id"] not in EXCLUDED
        and o["expires_tick"] > tick
        and 0 < o["remaining_qty"] < math.inf
        and 0 < o["limit_price"] < math.inf
    ]
    bids = []
    for order in eligible:
        if order["side"] != "buy" or not 0 < order["escrowed_cash"] < math.inf:
            continue
        cash = Decimal(str(order["escrowed_cash"]))
        price = Decimal(str(order["limit_price"]))
        required = Decimal(str(order["remaining_qty"])) * price
        if required > cash:
            # Partial fills subtract quantity and escrow independently in binary.
            tolerance = min(Decimal("1e-8"), 4 * Decimal(str(math.ulp(float(cash)))))
            if required - cash > tolerance:
                continue
            covered = float(cash / price)
            if Decimal(str(covered)) * price > cash:
                covered = math.nextafter(covered, 0)
            if covered <= 0:
                continue
            order = dict(order, remaining_qty=min(covered, order["remaining_qty"]))
        bids.append(order)
    bps = book.get("clearing_fee_bps")
    if bps is None or not 0 <= bps < 10000:
        return bids, []
    fee = Decimal(str(bps)) / 10000
    screens = []
    for bid in bids:
        net = Decimal(str(bid["limit_price"])) * (1 - fee)
        ceiling = net / Decimal("1.25")
        suppliers = []
        for ask in eligible:
            if (
                ask["side"] != "sell"
                or ask["commodity"] != bid["commodity"]
                or ask["company_id"] == bid["company_id"]
            ):
                continue
            qty = min(ask["remaining_qty"], bid["remaining_qty"])
            delivered_budget = ceiling - Decimal(str(ask["limit_price"])) * (1 + fee)
            suppliers.append(
                {
                    "order": ask["id"],
                    "company": ask["company_id"],
                    "origin": ask["node_id"],
                    "ask_per_t": ask["limit_price"],
                    "tonnes": qty,
                    "max_other_costs": money(delivered_budget * Decimal(str(qty))),
                    "requires_transport": ask["node_id"] != bid["node_id"],
                    "expires": min(bid["expires_tick"], ask["expires_tick"]),
                    "bookable": False,
                }
            )
        screens.append(
            {
                "bid": bid["id"],
                "commodity": bid["commodity"],
                "destination": bid["node_id"],
                "max_source_per_t_before_extras": money(ceiling / (1 + fee)),
                "target_source_per_t_before_extras": money(
                    net / Decimal("1.40") / (1 + fee)
                ),
                "suppliers": sorted(suppliers, key=lambda q: q["ask_per_t"]),
            }
        )
    return bids, screens


# Published Earth export bases per tonne, distinct from fabrication catalog prices.
EXPORTS = {
    "refined_rare": ("rare_metals", 58500),
    "thorium_isotopes": ("rare_metals", 92000),
    "pgms": ("rare_metals", 105000),
    "zero_g_semiconductors": ("zero_g_manufacturing", 137700),
    "zblan_fiber": ("zero_g_manufacturing", 175000),
    "zero_g_biopharma": ("zero_g_manufacturing", 241800),
}


def resale(book, tick):
    """Indicative end-market proceeds. Neither custody nor return rights inferred."""
    bps = book.get("clearing_fee_bps")
    if bps is None or not 0 <= bps < 10000:
        return []
    sectors = book.get("macro_economy", {}).get("sectors", {})
    rows = []
    for ask in book["orders"]:
        if (
            ask["side"] != "sell"
            or ask["company_id"] in EXCLUDED
            or ask["expires_tick"] <= tick
            or ask["commodity"] not in EXPORTS
        ):
            continue
        name, base = EXPORTS[ask["commodity"]]
        market = sectors.get(name, {})
        cap = market.get("demand_capacity", 0)
        supply = market.get("tick_world_supply", -1)
        qty = min(ask["remaining_qty"], ask.get("escrowed_provenance") or 0)
        if not (
            0 < cap < math.inf
            and 0 <= supply < math.inf
            and 0 < qty < math.inf
            and 0 < ask["limit_price"] < math.inf
        ):
            continue
        gross = export(base, qty, supply, cap)
        cost_cents = math.ceil(
            Decimal(str(qty))
            * Decimal(str(ask["limit_price"]))
            * (100 + Decimal(str(bps)) / 100)
        )
        ceiling = math.floor(gross * 80)
        rows.append(
            {
                "order": ask["id"],
                "seller": ask["company_id"],
                "origin": ask["node_id"],
                "commodity": ask["commodity"],
                "tonnes": qty,
                "purchase": cost_cents / 100,
                "earth_gross": math.floor(gross * 100) / 100,
                "max_delivered_cost": ceiling / 100,
                "max_room": (ceiling - cost_cents) / 100,
                "target_room": (math.floor(gross * 1000 / 14) - cost_cents) / 100,
                "bookable": False,
            }
        )
    return rows


def return_quotes(rfps, book, tick):
    """Source lots for external award holders. The award belongs to the bidder."""
    bps = book.get("clearing_fee_bps")
    if bps is None or not 0 <= bps < 10000:
        return []
    fee = Decimal(str(bps)) / 10000
    options = []
    for r in rfps:
        if (
            r.get("kind") != "commodity_delivery"
            or r["target_node"] != "earth"
            or r["deadline_tick"] <= tick
            or r["winners"]
            or not r["quantity"] > 0
        ):
            continue
        for customer, award in r["awarded_bidders"].items():
            if customer in EXCLUDED or not award > 0:
                continue
            for ask in book["orders"]:
                if (
                    ask["side"] != "sell"
                    or ask["company_id"] in EXCLUDED
                    or ask["company_id"] == customer
                    or ask["commodity"] != r["commodity"]
                    or ask["expires_tick"] <= tick
                    or ask["remaining_qty"] < r["quantity"]
                    or (ask.get("escrowed_provenance") or 0) < r["quantity"]
                    or not ask["limit_price"] > 0
                ):
                    continue
                cost = (
                    Decimal(str(ask["limit_price"]))
                    * Decimal(str(r["quantity"]))
                    * (1 + fee)
                )

                def room(markup, award=award, cost=cost):
                    return float(
                        (Decimal(str(award)) / Decimal(markup) - cost).quantize(
                            Decimal("0.01"), rounding=ROUND_FLOOR
                        )
                    )

                options.append(
                    {
                        "rfp": r["id"],
                        "customer": customer,
                        "supplier": ask["company_id"],
                        "order": ask["id"],
                        "origin": ask["node_id"],
                        "commodity": r["commodity"],
                        "tonnes": r["quantity"],
                        "deadline": r["deadline_tick"],
                        "offer_expires": ask["expires_tick"],
                        "purchase_with_fee": math.ceil(cost * 100) / 100,
                        "target_room": room("1.40"),
                        "max_room": room("1.25"),
                        "bookable": False,
                    }
                )
    return options


def carrier_quotes(tonnes, quotes):
    matches = []
    for q in quotes:
        if (
            q["service_kind"] not in ("launch_rideshare", "haulage")
            or not q.get("destination_node")
            or not 0 < tonnes <= q["capacity"]
        ):
            continue
        terms = q["description"]
        minimum = re.search(r"(\d+(?:\.\d+)?)\s*t\s*min", terms, re.IGNORECASE)
        if minimum and tonnes < float(minimum[1]):
            continue
        if (
            not re.search(r"/t\b|per tonne", terms, re.IGNORECASE)
            or q["unit_price"] <= 0
        ):
            continue
        price = math.ceil(q["unit_price"] * tonnes)
        matches.append(
            {
                "id": q["id"],
                "supplier": q["company_id"],
                "freight": price,
                "per_t": q["unit_price"],
                "origin": q["node_id"],
                "destination": q["destination_node"],
                "target_before_extras": math.ceil(price * 14 / 10),
            }
        )
    return sorted(matches, key=lambda m: m["freight"])


def screen_load(tonnes, subtotal, quotes):
    return {
        "vehicle_fuel_per_t": round(subtotal / tonnes, 2),
        "carrier_scenarios": carrier_quotes(
            tonnes, [q for q in quotes if q["node_id"].startswith("earth_")]
        ),
        "qualified": False,
    }


def optimize(contracts, quotes, risks, tick):
    groups = defaultdict(list)
    for c in contracts:
        t = c["terms"]
        if (
            c["status"] == "proposed"
            and c["counterparty_id"] == US
            and c["proposer_id"] not in EXCLUDED
            and c["deadline_tick"] > tick
            and t["kind"] == "haulage"
            and t["quantity"] > 0
            and c["payment"] > 0
        ):
            groups[
                t["from_node"], t["to_node"], t["commodity"], c["deadline_tick"]
            ].append(c)
    routes = []
    for (src, dst, commodity, deadline), rows in groups.items():
        tonnes = sum(r["terms"]["quantity"] for r in rows)
        sale = sum(r["payment"] for r in rows)
        matches = [
            m
            for m in carrier_quotes(tonnes, quotes)
            if (m["origin"], m["destination"]) == (src, dst)
        ]
        for m in matches:
            m["room_for_other_costs_at_25pct"] = (
                math.floor(sale * 80) / 100 - m["freight"]
            )
        routes.append(
            {
                "origin": src,
                "destination": dst,
                "commodity": commodity,
                "deadline": deadline,
                "tonnes": tonnes,
                "customers": [r["proposer_id"] for r in rows],
                "contracts": [r["id"] for r in rows],
                "sale": sale,
                "quotes": sorted(matches, key=lambda m: m["freight"]),
                "risk_pct": risks.get(dst, {}).get("collision_risk_pct"),
                "return_to_earth": dst.startswith("earth"),
                "backhaul": [
                    r["id"] for k, g in groups.items() if k[:2] == (dst, src) for r in g
                ],
                "bookable": False,
            }
        )
    return routes


def division_records(cache):
    """Read BnL desk evidence. A draft or an old snapshot never releases stock."""
    result = {}
    for division, name in {
        "RareEarths": "bnlrareearths.sqlite",
        "Pharma": "pharma/ledger.sqlite",
        "Refinery": "refinery/ledger.sqlite",
        "Semiconductors": "co-36910-semiconductors.sqlite",
        "Satellites": "co-36910-satellites.sqlite",
    }.items():
        result[division] = None
        path = cache / name
        if not path.is_file():
            continue
        try:
            with closing(
                sqlite3.connect(
                    path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1
                )
            ) as db:
                if division == "Satellites":
                    result[division] = {
                        "recorded_actions": [
                            r[0]
                            for r in db.execute(
                                "select name from actions where receipt is not null"
                            )
                        ]
                    }
                    continue
                row = db.execute(
                    "select raw from desk order by id desc limit 1"
                    if division == "RareEarths"
                    else "select report from cycles order by tick desc limit 1"
                ).fetchone()
                if not row:
                    continue
                data = json.loads(row[0])
                if data.get("company") != US:
                    continue
                result[division] = {
                    k: data[k]
                    for k in (
                        "tick",
                        "epoch",
                        "status",
                        "capacity_t_per_tick",
                        "inventory",
                        "confirmed_contracts",
                        "factory",
                        "stock",
                    )
                    if k in data
                }
                if division == "RareEarths":
                    result[division]["freight_requests"] = data["market"].get(
                        "freight_requests", []
                    )
        except (sqlite3.Error, ValueError, KeyError):
            result[division] = {"unavailable": True}
    return result


def dashboard(report):
    lines = [
        "# BnL Freight",
        "",
        f"{report['status']} · co-36910 · Tick {report.get('tick', '—')}",
        "",
        report.get("reason", ""),
        "| Metric | Value |",
        "|---|---:|",
    ]
    for key, value in report["metrics"].items():
        lines.append(
            f"| {key.replace('_', ' ')} | {value if value is not None else '—'} |"
        )
    debt = (report.get("shared_score") or {}).get("credit_debt")
    if debt is not None:
        lines.extend(
            [
                "",
                f"Shared BnL debt ${debt:,.2f} · Freight liabilities shown separately above.",
            ]
        )
    for lot in report.get("resale", []):
        lines.extend(
            [
                "",
                f"Earth resale estimate · {lot['order']} · {lot['tonnes']} t {lot['commodity']} · gross ${lot['earth_gross']:,.2f} · stock plus fee ${lot['purchase']:,.2f} · room for return and other costs at 25% markup ${lot['max_room']:,.2f}. Export rights unverified.",
            ]
        )
    for option in report.get("return_quotes", []):
        lines.extend(
            [
                "",
                f"Potential return for {option['customer']} · {option['tonnes']} t {option['commodity']} from {option['origin']} · ${option['purchase_with_fee']:,.2f} including purchase fee. Remaining allowance for transport and all other costs at 40% markup is ${option['target_room']:,.2f}. Buyer interest, eligibility and delivery unconfirmed.",
            ]
        )
    costs = report.get("engineering", {})
    if "subtotal" in costs:
        lines.extend(
            [
                "",
                "## Starter Lifter at SaxaVord",
                f"Build ${costs['build']:,.2f} · Estimated fuel purchase ${costs['fuel']:,.2f} · Subtotal ${costs['subtotal']:,.2f} before qualification, landing, insurance, logistics and failure costs.",
                "",
                "## Advertised routes",
                "Unverified capacity and terms. Prices use listing units.",
            ]
        )
        for q in report["quotations"]:
            if q.get("destination_node") and q["service_kind"] in (
                "launch_rideshare",
                "haulage",
            ):
                lines.append(
                    f"- {q['company_id']} · {q['node_id']} to {q['destination_node']} · ${q['unit_price']:,.2f} per listed unit"
                )
    if report.get("local_supply"):
        lines.extend(
            [
                "",
                "## Local supply listings",
                "",
                "Verify stock, units and carrier compatibility before quoting.",
            ]
        )
        for lot in report["local_supply"]:
            carriers = ", ".join(lot["carrier_listings"]) or "none"
            lines.append(
                f"- {lot['listing']} · {lot['seller']} · {lot['node']} · ${lot['listed_price']:,.2f} per listed unit · local carrier listings {carriers}"
            )
    for lot in report.get("sourcing", []):
        lines.append(
            f"- {lot['bid']} · {lot['commodity']} at {lot['destination']} · target purchase limit ${lot['target_source_per_t_before_extras']:,.2f}/t before freight and other costs · {len(lot['suppliers'])} listed lots"
        )
    for r in report.get("routes", []):
        lines.append(
            f"- Proposal {', '.join(r['contracts'])} · {r['tonnes']} t · {r['origin']} to {r['destination']} · ${r['sale']:,.2f} offered · cost ceiling ${r['max_total_cost']:,.2f} · deadline {r['deadline']} · unbooked"
        )
    return "\n".join(lines) + "\n"


def internal(listings, orders, contracts):
    return {
        "bnl_offers": [r for r in listings if r["company_id"] == US],
        "reserved_orders": [r for r in orders if r["company_id"] == US],
        "purchases": [r for r in contracts if r["proposer_id"] == US],
        "released_capital": 0,
        "released_cargo_t": 0,
    }


def negotiate(routes, engineering):
    for route in routes:
        cost = (
            engineering.get("subtotal")
            if route["origin"] == PORT
            and route["tonnes"] <= engineering.get("rated_t", 0)
            else None
        )
        route["build_fuel_per_t"] = round(cost / route["tonnes"], 2) if cost else None
        route["max_total_cost"] = math.floor(route["sale"] * 80) / 100
        route["target_total_cost"] = math.floor(route["sale"] * 1000 / 14) / 100
        route["position"] = position(
            {
                "vehicle": engineering.get("build"),
                "fuel": engineering.get("fuel"),
                "insurance": None,
                "landing": None,
                "qualification": None,
                "logistics": None,
                "failure": None,
            },
            route["sale"],
            None,
            None,
        )
        route["batna"] = (
            "Hold cash until custody, costs, escrow, qualification and capacity are verified."
        )
        route["supplier_quotes_needed"] = max(
            0, 3 - len({q["supplier"] for q in route["quotes"]})
        )


def schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS stopped(reason TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS restarts(tick INTEGER PRIMARY KEY,seq INTEGER,previous INTEGER,epoch INTEGER,at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS outreach(key TEXT PRIMARY KEY,payload TEXT,status TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS cycles(tick INTEGER,seq INTEGER,report TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS negotiations(raw TEXT PRIMARY KEY,first_tick INTEGER);
    CREATE TABLE IF NOT EXISTS market_fills(id TEXT PRIMARY KEY,tick INTEGER,buyer TEXT,seller TEXT,node TEXT,commodity TEXT,tonnes REAL,price REAL);
    CREATE TABLE IF NOT EXISTS customers(raw TEXT PRIMARY KEY,first_tick INTEGER);
    CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS entries(receipt TEXT PRIMARY KEY,kind TEXT CHECK(kind IN ('payment','expense','internal','negotiated')),party TEXT NOT NULL,cents INTEGER NOT NULL CHECK(typeof(cents)='integer' AND cents>0),CHECK(kind!='payment' OR party!='co-36910'));
    CREATE TABLE IF NOT EXISTS shipments(contract TEXT PRIMARY KEY,customer TEXT NOT NULL,craft TEXT,cargo TEXT,tonnes REAL CHECK(tonnes>0),status TEXT,liability_cents INTEGER DEFAULT 0);
    CREATE UNIQUE INDEX IF NOT EXISTS single_load ON shipments(cargo) WHERE status='active';
    CREATE UNIQUE INDEX IF NOT EXISTS single_craft ON shipments(craft) WHERE status='active';
    CREATE TABLE IF NOT EXISTS capacity(craft TEXT PRIMARY KEY,qualified_t REAL,health REAL);
    """)
    for field in ("quotations", "suppliers", "contracts"):
        db.execute(
            f"CREATE VIEW IF NOT EXISTS {field} AS SELECT tick,j.value FROM cycles,json_each(report,'$.{field}') j"
        )


def metrics(db):
    totals = defaultdict(
        float, db.execute("select kind,sum(cents)/100.0 from entries group by kind")
    )
    rev, cost = totals["payment"], totals["expense"]
    count, customers, used, due = db.execute(
        "select count(*),count(distinct customer),sum(tonnes),sum(liability_cents) from shipments where status='active'"
    ).fetchone()
    delivered = db.execute(
        "select sum(tonnes) from shipments where status='delivered'"
    ).fetchone()[0]
    cap = db.execute("select sum(qualified_t) from capacity").fetchone()[0] or 0
    return {
        "gross_external_revenue": rev,
        "expenses": cost,
        "profit": round(rev - cost, 2),
        "internal_savings": totals["internal"],
        "negotiated_savings": totals["negotiated"],
        "active_customers": customers,
        "confirmed_shipments": count,
        "available_t": max(0, cap - (used or 0)),
        "utilization": (used or 0) / cap if cap else None,
        "cost_per_delivered_t": cost / delivered if delivered else None,
        "sale_per_delivered_t": rev / delivered if delivered else None,
        "outstanding_liabilities": (due or 0) / 100,
        "roi": (rev - cost) / cost if cost else None,
        "target": TARGET,
        "progress_pct": 100 * (rev - cost) / TARGET,
        "fleet_health": "no qualified fleet" if not cap else "review required",
    }


def resume(db, epoch):
    """Explicit restart after review. run rolls back unless live continuity passes."""
    prior = db.execute(
        "select tick,seq,json_extract(report,'$.epoch') from cycles order by rowid desc limit 1"
    ).fetchone()
    if (
        not prior
        or not (
            (prior == (4726, 5519, 10) and epoch == 12)
            or (prior[0] >= 6414 and prior[1] >= 7979 and 12 <= prior[2] < epoch)
        )
        or db.execute("select reason from stopped").fetchall()
        != [("stream or match changed",)]
    ):
        return False
    db.execute(
        "insert into restarts(tick,seq,previous,epoch) values(?,?,?,?)", (*prior, epoch)
    )
    db.execute("delete from stopped where reason='stream or match changed'")
    return True


def inquiry_once(db, recipient, topic, body, submit):
    """Store intent before queueing. No automatic retries after uncertain outcomes."""
    if (
        not recipient
        or recipient in EXCLUDED
        or not re.fullmatch(r"co-\d+", recipient)
        or not topic.strip()
        or not body.strip()
    ):
        raise ValueError("invalid direct inquiry")
    if db.execute("select 1 from stopped").fetchone():
        raise RuntimeError("stopped")
    action = {
        "kind": "send_comms",
        "recipient_id": recipient,
        "topic": topic,
        "body": body,
    }
    payload = json.dumps(action, sort_keys=True)
    key = "freight-" + hashlib.sha256(payload.encode()).hexdigest()[:32]
    with db:
        first = db.execute(
            "insert or ignore into outreach(key,payload,status) values(?,?,'unconfirmed')",
            (key, payload),
        ).rowcount
    if first:
        result = submit({"actions": [action], "idempotency_key": key})
        if result.get("company_id") == US and result.get("queued") == 1:
            with db:
                db.execute("update outreach set status='queued' where key=?", (key,))
    return {
        "key": key,
        "status": db.execute(
            "select status from outreach where key=?", (key,)
        ).fetchone()[0],
    }


def cycle(db, get, hello, stop, cache_dir):
    balances = metrics(db)

    def halt(reason):
        db.execute("insert or ignore into stopped values(?)", (reason,))
        return {"status": "stop", "reason": reason, "metrics": balances}

    prior = db.execute("select reason from stopped").fetchone()
    if prior:
        return halt(prior[0])
    if stop:
        return halt("operator stop")
    if balances["profit"] >= TARGET:
        return halt("target reached")
    h = get("/v1/health")
    e = get("/v1/event")
    me = get("/v1/company/whoami")
    if (
        h["world_id"] != WORLD
        or e["date"] != "December 12, 2026"
        or me["company_id"] != US
        or me["home_spaceport_id"] != PORT
        or any(x["default_match_ticks"] != END or x["tick"] >= END for x in (h, e))
    ):
        return halt("match ended or identity changed")
    if h["paused"] or e["paused"] or h["status"] != "ok":
        return {"status": "paused", "metrics": balances}
    header = hello()
    last, seq = db.execute(
        "select tick,seq from cycles order by rowid desc limit 1"
    ).fetchone() or (4532, 5311)
    restart = db.execute(
        "select epoch from restarts order by tick desc limit 1"
    ).fetchone()
    if (
        header["company_id"] != US
        or header["stream_epoch"] != (restart[0] if restart else 10)
        or (restart and (header["current_tick"] < 5563 or header["latest_seq"] < 6779))
        or not last <= header["current_tick"] < END
        or header["latest_seq"] < seq
    ):
        return halt("stream or match changed")
    stream = get("/v1/company/stream?after_seq=0&limit=1000")
    packets = list(stream["packets"])
    while stream["has_more"]:
        after = packets[-1]["seq"]
        stream = get(f"/v1/company/stream?after_seq={after}&limit=1000")
        if (
            stream["company_id"] != US
            or not stream["packets"]
            or stream["packets"][0]["seq"] <= after
        ):
            raise ValueError("stream discontinuity")
        packets.extend(stream["packets"])
    tick = stream["current_tick"]
    catalog = get("/v1/catalog")
    if (
        stream["company_id"] != US
        or not last <= tick < END
        or stream["latest_seq"] < seq
        or catalog["meta"]["id"] != WORLD
        or not last <= catalog["tick"] < END
    ):
        return halt("snapshot discontinuity")
    pulses = [p["data"] for p in packets if p["kind"] == "telemetry_pulse"]
    pulse = pulses[-1] if pulses else {}
    messages = get("/v1/comms")["messages"] + [
        dict(p["data"], recipient_id=US, tick=p["tick"])
        for p in packets
        if p["kind"] == "dm_received"
    ]
    listings = get("/v1/p2p/listings")["listings"]
    contracts = get("/v1/p2p/contracts")["contracts"]
    leads = acquisition(db, messages, listings, tick)
    market = brokerage(listings)
    rfps = get("/v1/rfps")["rfps"]
    book = get("/v1/market/orderbook")
    orders = book["orders"]
    bids, screens = sourcing(book, max(tick, book.get("tick", tick)))
    board = get("/v1/leaderboard")["leaderboard"]
    risk = {
        n["id"]: {k: n.get(k) for k in ("collision_risk_pct", "orbital_debris_t")}
        for n in catalog["nodes"]
        if n["kind"] == "orbital"
    }
    fleet = engineering(catalog, pulse.get("home_weather"), cache_dir)
    if "subtotal" in fleet:
        fleet["load_scenarios"] = {
            mass: screen_load(float(mass), fleet["subtotal"], market["quotations"])
            for mass in fleet["local_trials"]
        }
    routes = optimize(contracts, market["quotations"], risk, tick)
    negotiate(routes, fleet)
    notices = []
    for route in routes:
        for cid in route["contracts"]:
            if db.execute("insert or ignore into alerts values(?)", (cid,)).rowcount:
                notices.append(cid)
    report = dict(
        status="read-only",
        company=US,
        tick=tick,
        epoch=header["stream_epoch"],
        metrics=balances,
        alerts=notices,
        leads=leads,
        **market,
        contracts=contracts,
        routes=routes,
        engineering=fleet,
        risks=risk,
        weather=pulse.get("home_weather"),
        assemblies=pulse.get("assemblies"),
        transits=pulse.get("in_transit_count"),
        internal=internal(listings, orders, contracts),
        division_evidence=division_records(cache_dir),
        shared_score=next(
            (x["score"] for x in board if x["score"]["company_id"] == US), None
        ),
        cash=me["cash_usd"],
        nev=me["net_economic_value"],
        stream_gap=bool(
            last != 4532 and seq and stream.get("min_available_seq", 0) > seq + 1
        ),
        shocks=catalog.get("active_shocks"),
        impacts=catalog.get("recent_impacts"),
        open_rfps=[
            r for r in rfps if r["release_tick"] <= tick < r["bid_deadline_tick"]
        ],
        return_prospects=[
            r
            for r in rfps
            if r["target_node"] == "earth"
            and r["deadline_tick"] > tick
            and r["awarded_bidders"]
            and not r["winners"]
        ],
        funded_goods_bids=bids,
        sourcing=screens,
        resale=resale(book, max(tick, book.get("tick", tick))),
        return_quotes=return_quotes(rfps, book, max(tick, book.get("tick", tick))),
        buyer_history=buyer_history(db, book.get("recent_trades", [])),
    )
    db.execute(
        "insert into cycles(tick,seq,report) values(?,?,?)",
        (tick, stream["latest_seq"], json.dumps(report, allow_nan=False)),
    )
    return report


def run(root, get, hello, stop=False, restart=None, dispatch=None):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        path = root / "ledger.sqlite"
        path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            schema(db)
            if restart is not None and not resume(db, restart):
                raise ValueError("unapproved checkpoint")
            report = cycle(db, get, hello, stop, root.parent)
            if restart is not None and report["status"] != "read-only":
                raise RuntimeError("restart failed continuity checks")
            if dispatch and report["status"] == "read-only":
                db.commit()
                dispatch(db, report)
        tmp = root / "dashboard.tmp"
        tmp.write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
        tmp.replace(root / "dashboard.json")
        tmp.write_text(dashboard(report))
        tmp.replace(root / "dashboard.md")
        return report


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--resume-epoch", type=int)
    parser.add_argument("--inquire", nargs=3, metavar=("COMPANY", "TOPIC", "BODY"))
    parser.add_argument(
        "--bridge",
        action="store_true",
        help="sample again at +60s for short server retention",
    )
    args = parser.parse_args()
    start = time.monotonic()
    with closing(API(token())) as api:

        def hello():
            ticket = api.post("/v1/company/ws-ticket")["ticket"]
            query = urlencode({"ticket": ticket, "after_seq": 0})
            with connect(
                f"wss://{HOST}/ws/company/stream?{query}", proxy=None, close_timeout=2
            ) as ws:
                header = json.loads(ws.recv(timeout=10))
                if header["kind"] != "hello":
                    raise ValueError("missing stream identity")
                return header

        for attempt in range(2 if args.bridge else 1):
            if attempt:
                time.sleep(max(0, start + 60 - time.monotonic()))

            def dispatch(db, report):
                if report["stream_gap"] or report["epoch"] < 12:
                    raise RuntimeError("review stream before outreach")
                print(
                    json.dumps(
                        inquiry_once(
                            db,
                            *args.inquire,
                            lambda data: api.post("/v1/company/actions", data),
                        )
                    )
                )

            result = run(
                ROOT,
                api.get,
                hello,
                args.stop,
                args.resume_epoch if not attempt else None,
                dispatch if args.inquire and not attempt else None,
            )
            print(
                json.dumps(
                    {
                        k: result[k]
                        for k in (
                            "status",
                            "reason",
                            "tick",
                            "metrics",
                            "alerts",
                            "stream_gap",
                        )
                        if k in result
                    }
                ),
                flush=True,
            )
            if result["status"] != "read-only":
                break


if __name__ == "__main__":
    main()
