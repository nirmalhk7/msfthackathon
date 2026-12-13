"""BnL read-only chip desk. Run from repo root with python -m ground.semiconductors."""

import fcntl
import json
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from websockets.sync.client import connect

from .rareearths import token
from .satellites import carriers
from .station import API, HOST

US = "co-36910"
INTERNAL = {US, "co-40217"}  # Legacy BnLSatellites registration
HOME = "earth_saxavord"
WORLD = "cislunar_nea"
DB = Path(".cache/co-36910-semiconductors.sqlite")
TARGET = 50_000_000
CHIP = "zero_g_semiconductors"
INPUT = {"refined_rare": 0.35, "silicon": 0.9}
OUTPUT = 0.55
GOODS = [*INPUT, CHIP]
COSTS = {
    "materials",
    "inbound",
    "manufacturing",
    "cooling",
    "infrastructure",
    "delivery",
    "fees",
}
TOPIC = re.compile(
    r"semicon|\bchips?\b|zero[ _-]?g\b|microgravity|silicon|refined[ _]rare|shipyard|haulage|reentry|freight",
    re.IGNORECASE,
)


def journal(db):
    db.execute("""CREATE TABLE IF NOT EXISTS receipts(
        id TEXT PRIMARY KEY,kind TEXT,amount REAL,item TEXT,party TEXT,tonnes REAL)""")


def record(db, key, kind, amount, item=None, party=None, tonnes=0):
    """Only reconciled division receipts. Cash expenses recognized immediately."""
    journal(db)
    if not key or not all(math.isfinite(x) and x >= 0 for x in (amount, tonnes)):
        raise ValueError("invalid receipt")
    if kind == "sale" and party in INTERNAL:
        return
    if (
        kind not in {"sale", "expense", "production", "input", "used"}
        or (
            kind == "sale"
            and (not party or not amount or (item in GOODS and not tonnes))
        )
        or (kind in {"production", "input", "used"} and item not in GOODS)
    ):
        raise ValueError("invalid receipt")
    row = (key, kind, amount, item, party, tonnes)
    previous = db.execute("SELECT * FROM receipts WHERE id=?", (key,)).fetchone()
    if previous and previous != row:
        raise ValueError("conflicting receipt")
    db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,?,?,?)", row)


def accounts(db):
    journal(db)
    stock = dict.fromkeys(GOODS, 0.0)
    revenue = expense = produced = sold = chip_sales = 0
    customers = set()
    for _, kind, value, item, party, qty in db.execute("SELECT * FROM receipts"):
        if kind == "sale":
            revenue += value
            customers.add(party)
            if item in stock:
                stock[item] -= qty
            if item == CHIP:
                chip_sales += value
                sold += qty
        elif kind == "expense":
            expense += value
        else:
            stock[item] += -value if kind == "used" else value
            if kind == "production" and item == CHIP:
                produced += value
    profit = revenue - expense
    return {
        "revenue": revenue,
        "expenditure": expense,
        "realized_profit": profit,
        "inventory": stock,
        "produced_t": produced,
        "customers": sorted(customers),
        "roi": profit / expense if expense else None,
        "selling_price_per_t": chip_sales / sold if sold else None,
        "progress": profit / TARGET,
        "target": TARGET,
    }


def quote(gross, costs):
    if set(costs) != COSTS or any(
        v is None or not math.isfinite(v) or v < 0 for v in costs.values()
    ):
        return {"minimum": None, "qualifies": False}
    total = math.fsum(costs.values())
    floor = math.ceil(total * 125) / 100
    return {
        "minimum": floor,
        "qualifies": math.isfinite(gross) and gross >= floor and gross > 0,
        "projected_net": gross - total,
    }


def export(base, tonnes, supply, capacity):
    scale = capacity / 0.65
    return base * scale * math.log1p(tonnes / (scale + supply))


def procurement(asks, fee, inputs=INPUT):
    sources = {}
    for node in sorted({o["node_id"] for o in asks}):
        fills = []
        missing = {}
        for item, need in inputs.items():
            for o in sorted(asks, key=lambda o: o["limit_price"]):
                if o["node_id"] != node or o["commodity"] != item:
                    continue
                take = min(need, o["remaining_qty"])
                fills.append(
                    {
                        "order": o["id"],
                        "supplier": o["company_id"],
                        "item": item,
                        "tonnes": take,
                        "cost": take * o["limit_price"] * (1 + fee),
                    }
                )
                need -= take
                if need <= 0:
                    break
            if need > 0:
                missing[item] = need
        sources[node] = {
            "fills": fills,
            "missing": missing,
            "materials": None if missing else round(sum(f["cost"] for f in fills), 6),
        }
    return sources


def manufacturing(catalog, recipe):
    parts = {m["kind"]: m for m in catalog["modules"]}
    port = next(p for p in catalog["earth_spaceports"] if p["id"] == HOME)
    designs = []
    for cooling in ([], ["radiator"]):
        modules = ["shipyard_core", "solar_array", *cooling]
        items = [parts[k] for k in ["frame_orbital", *modules]]

        def total(key, items=items):
            return sum(p[key] for p in items)

        # Conservative full-load bounds, before eclipse and wear.
        load = total("power_draw_kw") * recipe["energy_multiplier"]
        heat = total("heat_gen_kw") * recipe["heat_multiplier"]
        if (
            len(modules) <= items[0]["slot_capacity"]
            and total("heat_reject_kw") >= heat
            and total("power_gen_kw") >= load
            and total("mass_t") - items[0]["mass_t"] <= items[0]["max_payload_mass_t"]
        ):
            designs.append(
                {
                    "modules": modules,
                    "tonnes": round(total("mass_t"), 3),
                    "cost": math.ceil(
                        round(total("import_cost") * port["manufacturing_cost_mult"], 6)
                    ),
                    "min_solar_flux": load / total("power_gen_kw"),
                    "heat_headroom_kw": total("heat_reject_kw") - heat,
                }
            )
    return min(designs, key=lambda d: d["cost"], default=None)


def sales(get, tick, packets):
    messages = get("comms")["messages"] + [
        p["data"] for p in packets if p["kind"] == "dm_received"
    ]
    leads = {
        m["id"]: m
        for m in messages
        if m.get("sender_id") not in INTERNAL
        and m.get("recipient_id") in (US, None)
        and TOPIC.search(str(m.get("topic")) + " " + str(m.get("body")))
    }
    contracts = [
        c
        for c in get("p2p/contracts")["contracts"]
        if c["counterparty_id"] == US
        and c["proposer_id"] not in INTERNAL
        and c["status"] == "proposed"
        and c["deadline_tick"] > tick
        and c["terms"].get("commodity") in GOODS
    ]
    rfps = get("rfps")
    tenders = [
        r
        for r in rfps["rfps"]
        if r["commodity"] in GOODS
        and r["release_tick"] <= tick < r["bid_deadline_tick"]
    ]
    yards = sorted(
        [
            u
            for u in rfps["public_utilities"]
            if u["company_id"] not in INTERNAL
            and u["tariff"]["public_access"]
            and u["tariff"]["shipyard_fee_per_t"] is not None
        ],
        key=lambda u: u["tariff"]["shipyard_fee_per_t"],
    )
    listings = [
        l for l in get("p2p/listings")["listings"] if l["company_id"] not in INTERNAL
    ]
    return {
        "leads": list(leads.values()),
        "contracts": contracts,
        "tenders": tenders,
        "yards": yards,
        "listings": [l for l in listings if TOPIC.search(l["description"] or "")],
        "license_asks": sorted(
            l["unit_price"] for l in listings if l["service_kind"] == "software_license"
        ),
    }, listings


def logistics(bids, asks, sources, fee, earth):
    routes = []
    for order in [b for b in bids if b["commodity"] == CHIP] + [None]:
        node = order["node_id"] if order else "earth"
        gross = (
            order["limit_price"] * min(OUTPUT, order["remaining_qty"])
            if order
            else earth
        )
        net = gross * (1 - fee) if order else gross
        materials = sources.get(node, {}).get("materials") if order else None
        costs = {
            "materials": materials,
            "inbound": 0 if materials is not None else None,
            "manufacturing": None,
            "cooling": None,
            "infrastructure": None,
            "delivery": 0 if order else None,
            "fees": gross - net,
        }
        routes.append(
            dict(
                destination=node,
                gross=gross,
                ceiling_ex_fees=round(gross / 1.25 - (gross - net), 6),
                full_batch=not order or order["remaining_qty"] >= OUTPUT,
                costs=costs,
                **quote(gross, costs),
            )
        )
    spreads = []
    for a in asks:
        for b in bids:
            if (
                a["node_id"] != b["node_id"]
                or a["commodity"] != b["commodity"]
                or a["company_id"] == b["company_id"]
            ):
                continue
            cost = a["limit_price"] * (1 + fee)
            proceeds = b["limit_price"] * (1 - fee)
            # Both clearing fees are expenses in the markup denominator.
            minimum = math.ceil(100 * cost / (0.8 - fee)) / 100
            if b["limit_price"] >= minimum:
                spreads.append(
                    {
                        "minimum_per_t": minimum,
                        "executable": False,
                        "ask": a["id"],
                        "bid": b["id"],
                        "item": a["commodity"],
                        "tonnes": min(a["remaining_qty"], b["remaining_qty"]),
                        "net": round(proceeds - cost, 6),
                        "warning": "Indicative per tonne only. Uniform clearing may remove spread.",
                    }
                )
    return routes, spreads


def review(get, me, book, catalog, stream, recipe):
    tick = book["tick"]
    fee = book["clearing_fee_bps"] / 10000
    orders = [
        o
        for o in book["orders"]
        if o["commodity"] in GOODS
        and o["company_id"] not in INTERNAL
        and o["remaining_qty"] > 0
        and o["expires_tick"] > tick
        and o["limit_price"] > 0
    ]
    asks = sorted(
        (o for o in orders if o["side"] == "sell"), key=lambda o: o["limit_price"]
    )
    bids = sorted(
        (o for o in orders if o["side"] == "buy"), key=lambda o: -o["limit_price"]
    )
    sources = procurement(asks, fee)
    market = catalog["economy"]["market"]
    sector = book["macro_economy"]["sectors"]["zero_g_manufacturing"]
    base = market["base_prices"][CHIP] * market["earth_price_multipliers"][CHIP]
    earth = export(base, OUTPUT, sector["tick_world_supply"], sector["demand_capacity"])
    factory = manufacturing(catalog, recipe)
    orbits = {
        n["id"]: [n["orbital_debris_t"], n["collision_risk_pct"], n["solar_flux"]]
        for n in catalog["nodes"]
        if n["kind"] == "orbital" and n["gravity_ms2"] == 0 and n["id"] != "sun"
    }
    quiet = [
        k
        for k, (dust, risk, flux) in orbits.items()
        if factory and dust == risk == 0 and flux >= factory["min_solar_flux"]
    ]
    sales_data, listings = sales(get, tick, stream["packets"])
    routes, spreads = logistics(bids, asks, sources, fee, earth)
    freight = carriers(listings, sum(INPUT.values()))
    scores = [row["score"] for row in get("leaderboard")["leaderboard"]]
    ours = next(s for s in scores if s["company_id"] == US)
    pulses = [p["data"] for p in stream["packets"] if p["kind"] == "telemetry_pulse"]
    return dict(
        status="read-only",
        tick=tick,
        catalog_tick=catalog["tick"],
        company=US,
        cash=me["cash_usd"],
        nev=me["net_economic_value"],
        budget=0,
        debt=ours["credit_debt"],
        escrow=ours["escrowed_cash"],
        company_yard=ours["vacuum_shipyard_deployed"],
        company_assemblies=ours["assembly_count"],
        fleet=pulses[-1]["assemblies"] if pulses else None,
        competing_yards=[
            s["company_id"]
            for s in scores
            if s["company_id"] not in INTERNAL and s["vacuum_shipyard_deployed"]
        ],
        recipe=recipe,
        capacity_t_per_tick=0,
        manufacturing_cost_per_t=None,
        factory=factory,
        orbits=orbits,
        quiet=quiet,
        sector=sector,
        earth_base=base,
        earth_export_per_t=earth / OUTPUT,
        earth_mid={i: catalog["spot_prices_earth"][i] for i in GOODS},
        asks=asks,
        bids=[b for b in bids if b["commodity"] == CHIP],
        sources=sources,
        raw_bids=[b for b in bids if b["commodity"] != CHIP],
        fee=fee,
        trades=[t for t in book["recent_trades"] if t["commodity"] in GOODS],
        freight=freight,
        scenarios=scenarios(sources, freight, quiet, routes, factory),
        kit_freight=carriers(listings, factory["tonnes"]) if factory else [],
        routes=routes,
        arbitrage=spreads,
        distribution=[x for x in spreads if x["item"] == CHIP],
        **sales_data,
    )


class Reader(API):
    def hello(self):
        with connect(
            f"wss://{HOST}/ws/company/stream?after_seq=0",
            additional_headers={"Authorization": self.client.headers["Authorization"]},
            proxy=None,
            close_timeout=2,
            open_timeout=10,
        ) as ws:
            return json.loads(ws.recv(timeout=10))


def scenarios(sources, freight, quiet, routes, factory):
    """Nominal one-batch screen. No amortization against speculative future sales."""
    result = []
    for node in quiet:
        for origin, source in sources.items():
            if source["materials"] is None:
                continue
            inbound = (
                0
                if origin == node
                else min(
                    (
                        f["freight"]
                        for f in freight
                        if f["origin"] == origin and f["destination"] == node
                    ),
                    default=None,
                )
            )
            landed = source["materials"] + inbound if inbound is not None else None
            for route in routes:
                costs = route["costs"] | {
                    "materials": source["materials"],
                    "inbound": inbound,
                    "infrastructure": factory["cost"],
                    "delivery": 0 if node == route["destination"] else None,
                }
                result.append(
                    dict(
                        node=node,
                        origin=origin,
                        destination=route["destination"],
                        landed=landed,
                        costs=costs,
                        **quote(route["gross"], costs),
                    )
                )
    return result


def dashboard(r):
    if r["status"] != "read-only":
        return f"# BnL Semiconductors · {r['status']}\n{r.get('reason', '')}\n"
    a = r["accounts"]
    stock = a["inventory"]

    def money(value):
        return f"${value:,.2f}" if value is not None else "unknown"

    lines = [
        f"# BnL Semiconductors · {US} · read-only · tick {r['tick']}",
        f"**Realized profit {money(a['realized_profit'])} / ${TARGET:,} ({a['progress']:.4%})**",
        f"Revenue {money(a['revenue'])} · Expenditure {money(a['expenditure'])} · ROI "
        + (f"{a['roi']:.2%}" if a["roi"] is not None else "undefined at zero cost"),
        f"Company cash {money(r['cash'])} · Division budget $0 · Confirmed customers {a['customers'] or 'none'}",
        f"Chips {stock[CHIP]:g} t · Silicon {stock['silicon']:g} t · Refined rare {stock['refined_rare']:g} t",
        f"Produced {a['produced_t']:g} t · Capacity {r['capacity_t_per_tick']} t/tick · Manufacturing {money(r['manufacturing_cost_per_t'])}/t · Realized sale {money(a['selling_price_per_t'])}/t",
        "## Nominal 0.55 t batch",
        f"Earth export {money(r['earth_export_per_t'])}/t after demand impact, before costs. Physical return and provenance required.",
        f"Maximum all-in spend {money(r['routes'][-1]['ceiling_ex_fees'])} per Earth batch for 25% markup.",
        f"Zero-G supply {r['sector']['tick_world_supply']:g} t · External chip bids {len(r['bids'])} · Related messages {len(r['leads'])} · Replay gap {r['replay_gap']}",
        f"Quiet, sunlit candidates {', '.join(r['quiet']) or 'none'}. No verified production or return route.",
        "## Internal sourcing request · unallocated",
        "Refinery and RareEarths would need to quote 0.35 t refined rare and 0.90 t silicon at one orbital node. Satellites would need to confirm lift and quiet operation. Shared resources remain untouched.",
    ]
    if r["factory"]:
        lines.append(
            f"SaxaVord kit {money(r['factory']['cost'])} · {r['factory']['tonnes']} t before launch."
        )
    if r["freight"]:
        f = r["freight"][0]
        lines.append(
            f"Lowest advertised lift for 1.25 t of feedstock · {money(f['freight'])} from {f['origin']} to {f['destination']}. Origin access, cargo terms and onward delivery unverified."
        )
    if r["yards"]:
        y = r["yards"][0]
        lines.append(
            f"Lowest public berth · {y['company_name']} at {y['node_id']} for {money(y['tariff']['shipyard_fee_per_t'])}/t of spacecraft. No chip processing rights established."
        )
    lines.append(
        f"Repeat chip inquiries {r['repeat_inquiries'] or 'none'} · Contract leads {len(r['contracts'])} · Open tenders {len(r['tenders'])} · Indicative local spreads {len(r['arbitrage'])}"
    )
    if r["license_asks"]:
        lines.append(
            f"Software and blueprint listings start at {money(r['license_asks'][0])} across all categories. Asking prices do not establish demand."
        )
    for b in r["bids"]:
        lines.append(
            f"{b['company_id']} bids {money(b['limit_price'])}/t at {b['node_id']} for {b['remaining_qty']} t."
        )
    return "\n\n".join(lines) + "\n"


def cycle(api, path=DB):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        result = observe(api, path)
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
            f.write(dashboard(result))
        Path(f.name).replace(path.with_suffix(".md"))
        return result


def archived_messages(path, epoch, after, tick):
    # Reuse BnLRareEarths' local stream history only within the same company and epoch.
    archive = path.with_name("bnlrareearths.sqlite")
    if not archive.exists():
        return []
    with closing(
        sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True)
    ) as other:
        if other.execute("SELECT company FROM owner").fetchall() != [(US,)]:
            return []
        return [
            {"kind": "dm_received", "data": json.loads(raw)["data"]}
            for (raw,) in other.execute(
                """SELECT raw FROM packets JOIN runs ON packets.run=runs.id
            WHERE epoch=? AND kind='dm_received' AND seq>? AND tick<=?""",
                (epoch, after, tick),
            )
        ]


def inquiries(db, leads):
    db.execute("CREATE TABLE IF NOT EXISTS inquiries(id TEXT PRIMARY KEY, buyer TEXT)")
    for m in leads:
        text = str(m.get("topic", "")) + " " + str(m.get("body", ""))
        if re.search(r"semicon|\bchips?\b", text, re.IGNORECASE) and re.search(
            r"\b(need|buy|buying|wtb|wanted|seeking|request|quote)\b",
            text,
            re.IGNORECASE,
        ):
            db.execute(
                "INSERT OR IGNORE INTO inquiries VALUES(?,?)", (m["id"], m["sender_id"])
            )
    return [
        row[0]
        for row in db.execute(
            "SELECT buyer FROM inquiries GROUP BY buyer HAVING COUNT(*)>1 ORDER BY buyer"
        )
    ]


def observe(api, path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS cycles(tick INTEGER PRIMARY KEY, report TEXT)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS stopped(reason TEXT)")

        def stop(reason):
            db.execute("INSERT INTO stopped VALUES(?)", (reason,))
            return {"status": "stop", "reason": reason}

        previous = db.execute("SELECT reason FROM stopped").fetchone()
        if previous:
            return {"status": "stop", "reason": previous[0]}
        books = accounts(db)
        if books["realized_profit"] >= TARGET:
            return stop("profit target")

        def get(endpoint):
            return api.get("/v1/" + endpoint)

        h = get("health")
        me = get("company/whoami")
        event = get("event")
        tick = h["tick"]
        last = db.execute(
            "SELECT report FROM cycles ORDER BY tick DESC LIMIT 1"
        ).fetchone()
        prior = json.loads(last[0]) if last else {}
        if (
            me["company_id"] != US
            or me["name"] != "BnL Corp."
            or me["home_spaceport_id"] != HOME
            or h["world_id"] != WORLD
            or event["date"] != "December 12, 2026"
            or event["title"] != "SPACE RACE"
            or event["default_match_ticks"] != 10080
            or h["default_match_ticks"] != 10080
            or tick < max(4363, prior.get("tick", 0))
            or tick >= 10080
            or h["status"] in ("ended", "finished")
            or me["stream_latest_seq"] < prior.get("seq", 5022)
        ):
            return stop("identity, match boundary or clock reset")
        header = api.hello()
        if (
            header["kind"] != "hello"
            or header["company_id"] != US
            or header["stream_epoch"] != 10
            or not tick <= header["current_tick"] < 10080
            or header["latest_seq"] < me["stream_latest_seq"]
            or max(me["tick"], event.get("tick", tick)) >= 10080
        ):
            return stop("match stream changed")
        if h["paused"] or event.get("paused"):
            return {"status": "paused"}
        if h["status"] != "ok" or get("schema")["version"] != "18.4.0":
            return {"status": "hold", "reason": "status or schema"}
        catalog = get("catalog")
        if catalog["meta"]["id"] != WORLD:
            return stop("world changed")
        recipe = next(
            (
                r
                for r in catalog["recipes"]
                if r["id"] == "fabricate_zero_g_semiconductors"
            ),
            {},
        )
        if (
            recipe.get("inputs") != INPUT
            or recipe.get("outputs") != {CHIP: OUTPUT}
            or recipe.get("required_module") != "shipyard_core"
            or not recipe.get("vibration_sensitive")
        ):
            return {"status": "hold", "reason": "recipe changed"}
        stream = get("company/stream?after_seq=0&limit=1000")
        if stream["company_id"] != US or (
            stream.get("stream_epoch", 10) != 10
            or stream["latest_seq"] < header["latest_seq"]
        ):
            return stop("stream changed")
        book = get("market/orderbook")
        if (
            book["tick"] >= 10080
            or min(catalog["tick"], book["tick"], me["tick"]) < tick
        ):
            return stop("clock discontinuity or match end")
        stream["packets"] = stream["packets"] + archived_messages(
            path, header["stream_epoch"], prior.get("seq", 5022), book["tick"]
        )
        report = review(get, me, book, catalog, stream, recipe)
        report["repeat_inquiries"] = inquiries(db, report["leads"])
        report.update(
            accounts=books,
            epoch=header["stream_epoch"],
            seq=stream["latest_seq"],
            replay_gap=bool(
                prior and stream.get("buffer_evicted_before_tick", 0) > prior["tick"]
            ),
        )
        db.execute(
            "INSERT OR IGNORE INTO cycles VALUES(?,?)",
            (report["tick"], json.dumps(report, allow_nan=False)),
        )
        return report


if __name__ == "__main__":
    with closing(Reader(token())) as api:
        result = cycle(api)
    print(json.dumps(result, indent=2))
