"""BnL Pharma. Read-only by default. Optional nonbinding quote broadcasts."""

import argparse
import fcntl
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlencode

from websockets.sync.client import connect

from .programs.avoid import step_site
from .rareearths import token
from .refinery import END, US, WORLD, Procurement, design
from .satellites import PORT, carriers
from .station import API, HOST

DB = Path(".cache/pharma/ledger.sqlite")
ITEM = "zero_g_biopharma"
TARGET = 50_000_000
TOPIC = re.compile(
    r"pharma|biotech|protein crystal|monoclonal|zero.g manufactur|shipyard|refined.rare|silicon|water.ice|return freight|re.entry|downmass",
    re.IGNORECASE,
)


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(
        os.open(
            path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        ),
        "r+b",
    ) as handle:
        os.fchmod(handle.fileno(), 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def accounts(db):
    db.execute(
        "create table if not exists receipts(id text primary key, party text, revenue integer, cost integer, savings integer)"
    )
    db.execute(
        "create table if not exists lots(receipt text primary key, item text, tonnes real, basis_cents integer)"
    )
    db.execute(
        "create table if not exists commitments(id text primary key, deadline integer, liability_cents integer)"
    )
    db.execute("""create table if not exists estimates(
        node text primary key, evidence text not null, expires integer,
        manufacturing real, infrastructure real, downtime real, losses real, fees real,
        alternative_profit real, waiting_cost real, verified_return integer)""")
    obligations = [
        {"id": i, "deadline": d, "liability": a / 100}
        for i, d, a in db.execute("select * from commitments order by deadline")
    ]
    gross, cost, savings = [
        (x or 0) / 100
        for x in db.execute(
            "select sum(revenue),sum(cost),sum(savings) from receipts"
        ).fetchone()
    ]
    profit = gross - cost
    return {
        "inventory": dict(
            db.execute("select item,sum(tonnes) from lots group by item")
        ),
        "inventory_value": db.execute(
            "select coalesce(sum(basis_cents),0) from lots"
        ).fetchone()[0]
        / 100,
        "confirmed_contracts": obligations,
        "outstanding_liabilities": sum(c["liability"] for c in obligations),
        "gross_revenue": gross,
        "operating_expenditure": cost,
        "net_profit": profit,
        "negotiated_savings": savings,
        "roi_pct": 100 * profit / cost if cost else None,
        "target": TARGET,
        "progress_pct": 100 * profit / TARGET,
    }


def settle(db, receipt, party, revenue, cost, savings):
    """Local accounting for independently reconciled Pharma receipts in cents only."""
    if (
        not receipt
        or not party
        or any(type(x) != int or x < 0 for x in (revenue, cost, savings))
    ):
        raise ValueError("invalid settlement")
    if party != US:
        db.execute(
            "insert or ignore into receipts values(?,?,?,?,?)",
            (receipt, party, revenue, cost, savings),
        )


def review(db, messages, direct, contracts):
    db.execute(
        "create table if not exists negotiations(kind text,id text,record text,primary key(kind,id,record))"
    )
    for kind, rows in (
        ("public", messages),
        ("direct", direct),
        ("contract", contracts),
    ):
        for row in rows:
            raw = json.dumps(row, sort_keys=True)
            if (
                kind == "public"
                and not TOPIC.search(raw)
                and row.get("recipient_id") != US
            ):
                continue
            db.execute(
                "insert or ignore into negotiations values(?,?,?)",
                (kind, str(row.get("id", row.get("seq"))), raw),
            )
    return [
        json.loads(r[0])
        for r in db.execute(
            "select record from negotiations order by rowid desc limit 50"
        )
    ]


def procure(desk, inputs, node):
    """Compare independent suppliers including clearing and quoted point-to-point haulage."""
    result = {}
    for item, qty in inputs.items():
        offers = {}
        for ask in desk.asks:
            if ask["commodity"] != item or ask["remaining_qty"] < qty:
                continue
            routes = (
                [None]
                if ask["node_id"] == node
                else freight(desk, ask["node_id"], qty, {node})
            )
            if not routes:
                continue
            route = routes[0]
            shipping = route["total"] if route else 0
            price = ask["limit_price"]
            landed = qty * price * (1 + desk.fee) + shipping
            who = ask["company_id"]
            if who not in offers or offers[who]["landed"] > landed:
                offers[who] = {
                    "supplier": who,
                    "ask": ask["id"],
                    "expires": ask["expires_tick"],
                    "price": price,
                    "freight": shipping,
                    "carrier": route and route["id"],
                    "landed": landed,
                }
        result[item] = sorted(offers.values(), key=lambda x: x["landed"])
    return result


def freight(desk, node, qty, destinations):
    return sorted(
        [
            s | {"total": qty * s["unit_price"]}
            for s in desk.services
            if s["service_kind"] == "haulage"
            and s["node_id"] == node
            and s.get("destination_node") in destinations
            and s["capacity"] >= qty
        ],
        key=lambda x: x["total"],
    )


def export(base, qty, sector):
    # Integral of the published zero-g demand curve over our batch.
    scale = sector["demand_capacity"] / 0.65
    return base * scale * math.log1p(qty / (scale + sector["tick_world_supply"]))


def survival(state):
    controls = step_site(state, {})
    if controls["evade_conjunction"] or state.get("microgravity_disturbed_tick"):
        controls.update(enabled=False, duty_cycle=0)
    return controls


def factory(cat, recipe):
    mult = next(
        s["manufacturing_cost_mult"] for s in cat["earth_spaceports"] if s["id"] == PORT
    )
    plan = design(cat["modules"], recipe, mult)
    if plan:
        parts = {m["kind"]: m for m in cat["modules"]}
        draw = (
            parts[recipe["required_module"]]["power_draw_kw"]
            * recipe["energy_multiplier"]
        )
        # Nominal sunlight sensitivity only. No flight or runtime qualification.
        plan["nominal_control"] = survival(
            {
                "solar_gen_kw": plan["net_kw"] + draw,
                "nuclear_gen_kw": 0,
                "base_draw_kw": 0,
                "full_duty_draw_kw": draw,
                "bus_temp_k": 300,
                "sel_latched": False,
            }
        )
    return plan


def negotiate(costs, qty, gross, fee, alternative_profit, waiting_cost):
    required = {
        "inputs",
        "freight",
        "manufacturing",
        "fees",
        "infrastructure",
        "downtime",
        "losses",
    }
    if (
        not required <= costs.keys()
        or any(
            x is None or not math.isfinite(x) or x < 0
            for x in [
                *costs.values(),
                qty,
                gross,
                fee,
                alternative_profit,
                waiting_cost,
            ]
        )
        or not qty
        or fee >= 1 / 1.4
    ):
        return {
            "decision": "hold",
            "missing": sorted(k for k in required if costs.get(k) is None),
        }
    fixed = sum(costs.values())
    profit = gross * (1 - fee) - fixed
    batna = max(0, alternative_profit - waiting_cost)

    def price(markup):
        return (
            math.ceil(
                100
                * max(fixed * markup / (1 - markup * fee), (fixed + batna) / (1 - fee))
                / qty
            )
            / 100
        )

    ceiling = (
        min(gross * (0.8 - fee), gross * (1 - fee) - batna) - fixed + costs["inputs"]
    )
    return {
        "decision": "walk" if ceiling < costs["inputs"] else "counter",
        "floor_per_t": price(1.25),
        "target_per_t": price(1.4),
        "max_inputs": ceiling,
        "profit": profit,
        "batna": batna,
        "waiting_cost": waiting_cost,
    }


def price_quote(reference, cost, fee, stage, comparable, previous=None):
    """Whole game dollars per tonne. Unknown costs permit indications only."""
    if not 0 <= fee < 1 / 1.4 or reference <= 0 or stage not in range(3):
        return None
    floor = 1 if cost is None else math.ceil(cost * 1.25 / (1 - 1.25 * fee))
    target = reference if cost is None else cost * 1.4 / (1 - 1.4 * fee)
    price = min(
        math.ceil(target),
        math.floor(reference),
        *(math.ceil(x) - 1 for x in comparable),
    )
    if previous is not None:
        price = min(price, math.floor(previous * 95 / 100))
    price = max(price, floor)
    return price if previous is None or price < previous else None


def quote_stage(report, prior):
    """One opening plus up to two successive volume concessions."""
    tick = report["tick"]
    if (
        report["company"] != US
        or report["status"] != "read-only"
        or tick >= END
        or report["confirmed_contracts"]
        or report["gross_revenue"]
        or report["active_negotiations"]
        or len(prior) >= 3
    ):
        return None
    if not prior:
        return 0
    last, _, receipt = prior[-1]
    if not receipt or tick - last < 48:
        return None
    if any(row["commodity"] == ITEM for row in report["bids"] + report["trades"]):
        return None
    if any(
        r["commodity"] == ITEM and r["release_tick"] <= tick < r["bid_deadline_tick"]
        for r in report["tenders"]
    ):
        return None
    for row in report["history"] + report["direct"] + report["company_contracts"]:
        data = row.get("data", row)
        if data.get("sender_id") == US or data.get("tick", tick) < prior[0][0]:
            continue
        if re.search(
            r"pharma|protein crystal|monoclonal", json.dumps(data), re.IGNORECASE
        ):
            return None
    return len(prior)


def confirm(db, messages):
    for m in messages:
        if m["sender_id"] == US:
            db.execute(
                "update quotes set message=?,tick=? where body=? and message is null and tick<=?",
                (m["id"], m["tick"], m["body"], m["tick"]),
            )


def indicate(db, report):
    """Reserve a unique, explicitly nonbinding pricing inquiry before sending."""
    db.execute(
        "create table if not exists quotes(stage integer primary key,tick integer,price integer,body text,message text)"
    )
    prior = db.execute(
        "select tick,price,message from quotes order by stage"
    ).fetchall()
    stage = quote_stage(report, prior)
    if (
        stage is None
        or report["inventory"].get(ITEM)
        or report.get("stream_incomplete")
    ):
        return None
    qty = report["recipe"]["outputs"][ITEM] * (stage + 1)
    comparable = [
        a["limit_price"]
        for a in report["asks"]
        if a["commodity"] == ITEM
        and a["remaining_qty"] >= qty
        and a["node_id"] == "leo_return"
    ]
    price = price_quote(
        report["current_earth_price_per_t"] * 0.9,
        None,
        0,
        stage,
        comparable,
        prior[-1][1] if prior else None,
    )
    if not price:
        return None
    body = (
        f"BnL Pharma | Nonbinding presale indication for zero_g_biopharma at leo_return: ${price:,}/t for {qty:.2f} t minimum, buyer pickup. "
        "No stock. Subject to verified supply, costs and schedule. DM quantity and deadline. No deposits."
    )
    db.execute(
        "insert into quotes values(?,?,?,?,null)", (stage, report["tick"], price, body)
    )
    return {"stage": stage, "price": price, "body": body}


def anchors(terms, comparable_bundles, premium_supported):
    """Private first-round suggestions for like-for-like delivered bundles."""
    result = {}
    if terms["decision"] != "counter":
        return result
    if len(comparable_bundles) >= 3:
        result["opening_buy"] = (
            math.floor(100 * min(terms["max_inputs"], 0.75 * min(comparable_bundles)))
            / 100
        )
    if premium_supported:
        result["opening_sale_per_t"] = math.ceil(130 * terms["target_per_t"]) / 100
    return result


def screen(db, node, tick, landed, shipping, qty, gross):
    """Use only private, dated evidence for a complete nominal export batch."""
    row = db.execute(
        """select manufacturing,infrastructure,downtime,losses,fees,alternative_profit,waiting_cost,evidence
        from estimates where node=? and expires>? and verified_return=1 and length(trim(evidence))>0""",
        (node, tick),
    ).fetchone()
    costs = {"inputs": landed, "freight": shipping}
    if not row:
        return negotiate(costs, qty, gross, 0, None, None)
    costs.update(
        zip(
            ("manufacturing", "infrastructure", "downtime", "losses", "fees"),
            row[:5],
            strict=True,
        )
    )
    terms = negotiate(costs, qty, gross, 0, row[5], row[6])
    return terms | {"evidence": row[7], "all_costs": costs}


def publish(db, report, get, post):
    """Only broadcast a nonbinding indication. Never retry ambiguous sends."""
    if (
        report.get("epoch") != 12
        or report.get("status") != "read-only"
        or report.get("company") != US
    ):
        return None
    page = get("/v1/comms")
    if not report["tick"] <= page["tick"] < min(END, report["tick"] + 32):
        return None
    if db.execute(
        "select 1 from sqlite_master where type='table' and name='quotes'"
    ).fetchone():
        confirm(db, page["messages"])
    quote = indicate(db, report | {"history": report["history"] + page["messages"]})
    db.commit()
    if quote is None:
        return None
    action = {
        "kind": "send_comms",
        "topic": "BnL Pharma pricing",
        "recipient_id": None,
        "body": quote["body"],
    }
    response = post(
        "/v1/company/actions",
        {
            "actions": [action],
            "idempotency_key": f"bnl-pharma-12-{US}-{quote['stage']}",
        },
    )
    if response.get("company_id") != US or response.get("queued") != 1:
        raise RuntimeError("Quote queue unresolved. Check public messages.")
    for attempt in range(6):
        if attempt:
            time.sleep(1)
        confirm(db, get("/v1/comms")["messages"])
        message = db.execute(
            "select message from quotes where stage=?", (quote["stage"],)
        ).fetchone()[0]
        if message:
            return quote | {"message": message}
    raise RuntimeError("Public quote unconfirmed. Automatic resend disabled.")


def run(path, get, hello, post=None):
    with lock(path) as held:
        if not held:
            return {"status": "busy"}
        os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        path.chmod(0o600)
        with closing(sqlite3.connect(path)) as db, db:
            result = cycle(db, get, hello)
            if post is not None:
                result["broadcast"] = publish(db, result, get, post)
        tmp = path.with_suffix(".tmp")
        with os.fdopen(
            os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600),
            "w",
        ) as f:
            json.dump(result, f, indent=2, allow_nan=False)
        tmp.replace(path.with_suffix(".json"))
        return result


def cycle(db, get, hello):
    balances = accounts(db)
    db.execute("create table if not exists stopped(reason text primary key)")
    db.execute(
        "create table if not exists cycles(tick integer primary key,seq integer,report text)"
    )

    def stop(reason):
        db.execute("insert or ignore into stopped values(?)", (reason,))
        return dict(status="stop", reason=reason, **balances)

    prior = db.execute("select reason from stopped").fetchone()
    db.execute(
        "create table if not exists resumed(epoch integer primary key, prior_reason text)"
    )
    resumed = db.execute("select epoch from resumed").fetchone()
    checkpoint = db.execute(
        "select tick,seq from cycles order by tick desc limit 1"
    ).fetchone()
    restart = (
        not resumed
        and prior == ("match stream changed or ended",)
        and checkpoint == (4725, 5518)
    )
    if (prior and not restart) or balances["net_profit"] >= TARGET:
        return stop(prior[0] if prior else "target reached")
    h = get("/v1/health")
    event = get("/v1/event")
    me = get("/v1/company/whoami")
    if (
        h.get("status") in ("ended", "finished")
        or h["world_id"] != WORLD
        or me["company_id"] != US
        or me["home_spaceport_id"] != PORT
        or event["date"] != "December 12, 2026"
        or any(x["default_match_ticks"] != END for x in (h, event))
        or max(x["tick"] for x in (h, event, me)) >= END
    ):
        return stop("identity or match changed or ended")
    header = hello()
    previous, seq = db.execute(
        "select tick,seq from cycles order by tick desc limit 1"
    ).fetchone() or (4421, 5080)
    if (
        header["company_id"] != US
        or header["stream_epoch"] != (12 if restart or resumed else 10)
        or header["latest_seq"] < seq
        or not previous <= header["current_tick"] < END
    ):
        return stop("match stream changed or ended")
    if restart:
        db.execute("insert into resumed values(12,?)", prior)
        db.execute("delete from stopped where reason=?", prior)
    if h["paused"] or event["paused"]:
        return dict(status="paused", **balances)
    data = {
        key: get("/v1/" + key)
        for key in (
            "catalog",
            "market/orderbook",
            "comms",
            "p2p/contracts",
            "p2p/listings",
            "rfps",
            "leaderboard",
        )
    }
    stream = get("/v1/company/stream?after_seq=0&limit=1000")
    if (
        stream["company_id"] != US
        or data["catalog"]["meta"]["id"] != WORLD
        or max(stream["current_tick"], *(x["tick"] for x in data.values())) >= END
        or stream["latest_seq"] < header["latest_seq"]
    ):
        return stop("snapshot outside match")
    result = analyze(db, data, stream, me, balances)
    result["epoch"] = header["stream_epoch"]
    result["sibling_snapshots"] = divisions(
        Path(db.execute("pragma database_list").fetchone()[2]).parent.parent
    )
    db.execute(
        "insert or replace into cycles values(?,?,?)",
        (result["tick"], stream["latest_seq"], json.dumps(result)),
    )
    return result


def authenticate(api):
    ticket = api.post("/v1/company/ws-ticket")["ticket"]
    query = urlencode({"ticket": ticket, "after_seq": 0})
    with connect(
        f"wss://{HOST}/ws/company/stream?{query}", proxy=None, close_timeout=2
    ) as ws:
        header = json.loads(ws.recv(timeout=10))
        if header["kind"] != "hello":
            raise ValueError("missing stream identity")
        return header


def divisions(root):
    """Read sibling summaries, never treat shared stock as allocated."""
    reports = {}
    for name, file, query in [
        (
            "Semiconductors",
            "co-36910-semiconductors.sqlite",
            "select report from cycles order by tick desc limit 1",
        ),
        ("RareEarths", "bnlrareearths.sqlite", "select raw from desk"),
        ("Refinery", "refinery/dashboard.json", None),
    ]:
        path = root / file
        if not path.exists():
            continue
        try:
            if query:
                with closing(
                    sqlite3.connect(
                        path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1
                    )
                ) as db:
                    row = db.execute(query).fetchone()
                    if not row:
                        continue
                    report = json.loads(row[0])
            else:
                report = json.loads(path.read_text())
            if report.get("status") == "stop":
                reports[name] = {"status": "stop", "reason": report.get("reason")}
            elif report.get("company") == US:
                acc = report.get("accounts", report)
                reports[name] = {
                    "tick": report.get("tick"),
                    "epoch": report.get("epoch"),
                    "stock": acc.get("inventory", acc.get("stock")),
                    "profit": acc.get("realized_profit", acc.get("profit")),
                }
        except (sqlite3.Error, OSError, ValueError):
            reports[name] = None
    return reports


def analyze(db, data, stream, me, balances):
    cat = data["catalog"]
    book = data["market/orderbook"]
    tick = book["tick"]
    listings = data["p2p/listings"]["listings"]
    desk = Procurement(book, listings)
    recipe = next(r for r in cat["recipes"] if r["id"] == ITEM)
    inputs = recipe["inputs"]
    qty = recipe["outputs"][ITEM]
    goods = set(inputs) | {ITEM}
    sectors = book["macro_economy"]["sectors"]
    sector = sectors["zero_g_manufacturing"]
    base = cat["spot_prices_earth"][ITEM]
    gross = export(base, qty, sector)
    kit = factory(cat, recipe)
    earth = {"earth"} | {p["id"] for p in cat["earth_spaceports"]}
    routes = {}
    for node in cat["nodes"]:
        if node["kind"] != "orbital":
            continue
        location = node["id"]
        sources = procure(desk, inputs, location)
        missing = [k for k, v in sources.items() if not v]
        landed = None if missing else sum(v[0]["landed"] for v in sources.values())
        back = freight(desk, location, qty, earth)
        buyers = [
            b
            for b in desk.bids
            if b["commodity"] == ITEM
            and b["node_id"] == location
            and b["remaining_qty"] >= qty
        ]
        costs = {
            "inputs": landed,
            "freight": back[0]["total"] if back else None,
            "manufacturing": None,
            "fees": None,
            "infrastructure": None,
            "downtime": None,
            "losses": None,
        }
        terms = screen(db, location, tick, landed, costs["freight"], qty, gross)
        by_item = [
            {o["supplier"]: o["landed"] for o in offers} for offers in sources.values()
        ]
        bundles = [
            sum(item[who] for item in by_item)
            for who in set.intersection(*(set(item) for item in by_item))
        ]
        premium = any(
            b["limit_price"] >= 1.3 * terms.get("target_per_t", math.inf)
            for b in buyers
        )
        routes[location] = {
            "private_anchors": anchors(terms, bundles, premium),
            "sources": sources,
            "missing": missing,
            "return_quotes": back,
            "buyers": buyers,
            "costs": costs,
            "terms": terms,
            "procurement_gaps": {
                k: 3 - len(v) for k, v in sources.items() if len(v) < 3
            },
        }
    messages = data["comms"]
    packets = stream["packets"]
    direct = [p for p in packets if p["kind"] == "dm_received"]
    pulses = [p["data"] for p in packets if p["kind"] == "telemetry_pulse"]
    contracts = sorted(
        data["p2p/contracts"]["contracts"], key=lambda c: c["deadline_tick"]
    )
    history = review(db, messages["messages"], direct, contracts)
    scores = [r["score"] for r in data["leaderboard"]["leaderboard"]]
    own = next((s for s in scores if s["company_id"] == US), {})
    chip = next(
        (r for r in cat["recipes"] if r["id"] == "fabricate_zero_g_semiconductors"), {}
    )
    combined = {k: v + chip.get("inputs", {}).get(k, 0) for k, v in inputs.items()}
    last = db.execute("select max(tick) from cycles").fetchone()[0]
    gaps = {
        k: max(0, v.get("min_available_tick", tick) - last - 1) if last else None
        for k, v in (("public", messages), ("stream", stream))
    }
    viable = [
        r["terms"] for r in routes.values() if r["terms"]["decision"] == "counter"
    ]
    best = max(viable, key=lambda x: x["profit"], default=None)
    return dict(
        status="read-only",
        company=US,
        tick=tick,
        remaining_ticks=END - tick,
        sources={k: v["tick"] for k, v in data.items()},
        history_gaps=gaps,
        stream_incomplete=stream["has_more"],
        company_baseline={
            k: own.get(k)
            for k in (
                "cash",
                "credit_debt",
                "escrowed_cash",
                "net_economic_value",
                "assembly_count",
                "vacuum_shipyard_deployed",
                "inventory_value",
            )
        },
        company_assemblies=pulses[-1]["assemblies"] if pulses else None,
        satellite_company_revenues={
            k: me.get(k)
            for k in ("orbital_compute_revenue_usd", "beamed_power_revenue_usd")
        },
        recipe=recipe,
        solar_design_before_delivery=kit,
        sectors=sectors,
        gross_reference=base * qty,
        export_estimate=gross,
        current_earth_price_per_t=gross / qty,
        target_all_in_cost=gross / 1.4,
        maximum_all_in_cost=gross / 1.25,
        hold_cash_increment=0,
        expected_profit=best["profit"] if best else None,
        capacity_t_per_tick=0,
        manufacturing_cost_per_t=best["all_costs"]["manufacturing"] / qty
        if best
        else None,
        active_negotiations=[
            c
            for c in contracts
            if c["status"] == "proposed"
            and c["deadline_tick"] > tick
            and ITEM in str(c)
        ],
        company_contracts=contracts,
        history=history,
        direct=direct,
        tenders=[r for r in data["rfps"]["rfps"] if r["commodity"] in goods],
        competitors={
            s["company_id"]: s["name"]
            for s in scores
            if s["vacuum_shipyard_deployed"] and s["company_id"] != US
        },
        services=desk.services,
        licenses=[
            s
            for s in listings
            if s["service_kind"] == "software_license"
            and TOPIC.search(s["description"])
        ],
        kit_launch_leads=carriers(listings, kit["mass_t"]) if kit else [],
        joint_batch_scenario_only=combined,
        internal_processes=[
            r for r in cat["recipes"] if set(r["outputs"]) & set(inputs)
        ],
        shared_orders_excluded=desk.reserved,
        routes=routes,
        asks=[a for a in desk.asks if a["commodity"] in goods],
        bids=[a for a in desk.bids if a["commodity"] in goods],
        trades=[a for a in book["recent_trades"] if a["commodity"] in goods],
        **balances,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--indicate",
        action="store_true",
        help="Broadcast one nonbinding volume indication if eligible",
    )
    args = parser.parse_args()
    os.umask(0o077)
    with closing(API(token())) as api:
        result = run(
            DB, api.get, lambda: authenticate(api), api.post if args.indicate else None
        )
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "status",
                    "reason",
                    "tick",
                    "net_profit",
                    "export_estimate",
                    "history_gaps",
                    "active_negotiations",
                    "broadcast",
                )
                if k in result
            }
        )
    )
