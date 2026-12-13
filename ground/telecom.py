"""BnL Telecom. Read-only, December 12 match. Run from repository root."""

import fcntl
import json
import math
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from .programs import avoid
from .rareearths import token
from .satellites import carriers
from .semiconductors import Reader

US = "co-36910"
ROOT = Path(".cache/telecom")
TARGET = 50_000_000
HOME = "earth_saxavord"
TOPIC = re.compile(
    r"relay|peering|connectivity|downlink|blackout|bandwidth|\bdish\b|comms? coverage",
    re.IGNORECASE,
)


def compute_pass(distance_au, boosted):
    """150 Mbps high-gain pass only. Nominal single-cluster operating temperature."""
    raw = 150000 / (max(0.015, distance_au) ** 2 * 400)
    bandwidth = min(
        500000,
        max(25000 if distance_au <= 0.02 else 80, raw * 135 / 100 if boosted else raw),
    )
    return bandwidth, min(4.5, bandwidth / 1200)


def compute_quote(visible_ticks, buyer_activity):
    """Indicative listing only. Require an explicit negative activity check."""
    if buyer_activity is not False:
        return None
    price = 75 if visible_ticks < 100 else 50
    return {
        "kind": "publish_service_listing",
        "service_kind": "survey_intel",
        "node_id": "earth",
        "unit_price": price,
        "capacity": 1,
        "description": f"BnL ComputeLink. ${price} for high-gain bandwidth and compute estimates with and without relay boost. DM range in AU. No uptime promise or prepayment.",
    }


def routes(dishes, tick, longitude, limit):
    """Geometric candidates only. Excludes unpriced ads and ignores occlusion."""
    return [
        d["id"]
        for d in sorted(dishes, key=lambda d: d["price"])
        if d["price"] <= limit
        and abs((d["lon"] + 129.6 * tick - longitude + 180) % 360 - 180) <= 118
    ]


def network(listings, utilities, ports, tick):
    dishes = []
    ads = []
    for row in listings:
        desc = row["description"]
        if not TOPIC.search(desc):
            continue
        ads.append(row)
        if row["node_id"] not in ports or not re.search(
            "dish|peering", desc, re.IGNORECASE
        ):
            continue
        match = re.search(
            r"\$([\d,]+(?:\.\d+)?)\s*(?:/|per\s+)pass|dish\s+\$([\d,]+(?:\.\d+)?)",
            desc,
            re.IGNORECASE,
        )
        if match:
            price = float((match[1] or match[2]).replace(",", ""))
            dishes.append(
                {
                    "id": row["id"],
                    "owner": row["company_id"],
                    "port": row["node_id"],
                    "lon": ports[row["node_id"]]["lon_deg"],
                    "price": price,
                }
            )
    relays = [
        u
        for u in utilities
        if u["tariff"]["public_access"]
        and u["tariff"]["relay_price_per_cmd"] is not None
    ]
    prices = {d["id"]: d["price"] for d in dishes}
    prices.update(
        {r["assembly_id"]: r["tariff"]["relay_price_per_cmd"] for r in relays}
    )
    # Rotation repeats after 25 ticks. Sample one-degree corridors at this tick.
    coverage = [routes(dishes, tick, i, math.inf) for i in range(360)]
    return {
        "tariffs": prices,
        "dishes": dishes,
        "relay_tariffs": relays,
        "ads": ads,
        "uncovered_degrees": [i for i, x in enumerate(coverage) if not x],
        "unique_degrees": dict(Counter(x[0] for x in coverage if len(x) == 1)),
        "cheapest_by_degree": [x[0] if x else None for x in coverage],
    }


def designs(parts, mult):
    variants = {
        "relay": ["solar_array", "radiator"],
        "solar_relay": ["solar_power_transmitter", "radiator"],
        "compute_solar_relay": [
            "solar_power_transmitter",
            "compute_cluster",
            "radiator",
            "radiator",
        ],
    }
    result = {}
    for name, extra in variants.items():
        modules = ["frame_orbital", "comms_relay", "battery_bank", *extra]

        def total(key, modules=modules):
            return sum(parts[k][key] for k in modules)

        draw = total("power_draw_kw")
        spare = total("power_gen_kw") - draw
        cooling = total("heat_reject_kw") - total("heat_gen_kw")
        command = avoid.step_site(
            {
                "solar_gen_kw": total("power_gen_kw"),
                "nuclear_gen_kw": 0,
                "base_draw_kw": draw,
                "full_duty_draw_kw": draw,
                "bus_temp_k": 290,
                "sel_latched": False,
                "in_conjunction": True,
            },
            {},
        )
        result[name] = {
            "modules": modules,
            "tonnes": round(total("mass_t"), 3),
            "build": math.ceil(round(total("import_cost") * mult, 6)),
            "spare_kw": spare,
            "cooling_kw": cooling,
            "battery_hours": total("storage_kwh") / draw,
            "feasible": spare > 0
            and cooling >= 0
            and len(modules) - 1 <= parts["frame_orbital"]["slot_capacity"],
            "evades": command["evade_conjunction"],
            "qualified": False,
        }
    return result


def project(costs, price, remaining, deploy, downtime, sales_per_tick, per_customer):
    """Whole-horizon costs in USD. Incomplete estimates are lower bounds only."""
    total = sum(v for v in costs.values() if v is not None)
    ticks = max(0, remaining - deploy - downtime)
    sales = math.ceil(total / price) if price else None
    required = math.ceil(total * 1.25 / price) if price else None
    complete = all(
        costs.get(k) is not None
        for k in ("build", "launch", "qualification", "maintenance", "failure")
    )
    gross = (
        ticks * sales_per_tick * price if sales_per_tick is not None and price else None
    )
    return {
        "costs": costs,
        "productive_ticks": ticks,
        "price": price,
        "min_sales": sales,
        "markup_sales": required,
        "customers": math.ceil(required / per_customer)
        if per_customer and required
        else None,
        "payback_ticks": math.ceil(total / (sales_per_tick * price))
        if sales_per_tick and price
        else None,
        "revenue_per_tick": price * sales_per_tick if gross is not None else None,
        "cash_delta": gross - total if complete and gross is not None else None,
        "clears_markup": gross >= 1.25 * total
        if complete and gross is not None
        else None,
        "nev_delta": None,
    }


def engineering(catalog, ports, market, listings, remaining):
    parts = {p["kind"]: p for p in catalog["modules"]}
    fleet = (
        designs(parts, ports[HOME]["manufacturing_cost_mult"])
        if HOME in ports and parts
        else {}
    )
    dish = min((d["price"] for d in market["dishes"] if d["price"] > 0), default=None)
    relay = min(
        (
            r["tariff"]["relay_price_per_cmd"]
            for r in market["relay_tariffs"]
            if r["tariff"]["relay_price_per_cmd"] > 0
        ),
        default=None,
    )
    options = {"dish": (250000, dish, 0), "pad_and_dish": (900000, dish, 12)}
    if fleet:
        options["hosted_module"] = (
            math.ceil(
                parts["comms_relay"]["import_cost"]
                * ports[HOME]["manufacturing_cost_mult"]
            ),
            relay,
            0,
        )
    for name, row in fleet.items():
        quotes = carriers(listings, row["tonnes"])
        row["rideshares"] = quotes
        options[name] = (row["build"], relay, 0)
    screen = {}
    for name, (build, price, delay) in options.items():
        costs = {
            "build": build,
            "launch": 0 if name in ("dish", "pad_and_dish") else None,
            "qualification": None,
            "maintenance": None,
            "failure": None,
        }
        case = project(costs, price, remaining, delay, 0, None, None)
        case["zero_demand_loss_at_least"] = build
        case["best_case_required_sales_per_tick"] = (
            case["markup_sales"] / case["productive_ticks"]
            if case["markup_sales"] and case["productive_ticks"]
            else None
        )
        screen[name] = case
    return {
        "designs": fleet,
        "expansion": screen,
        "decision": "Hold cash. Upper bound on ticks, capital floors only. Demand, uptime and full costs unverified.",
        "hazards": {
            n["id"]: [n["orbital_debris_t"], n["collision_risk_pct"]]
            for n in catalog["nodes"]
            if n["id"]
            in {
                "leo_return",
                "sso_polar",
                "farside_relay",
                "eml2_halo",
                "eml4_shipyard",
                "lunar_gateway",
            }
        },
    }


def compare(baseline, trial):
    # Equal whole rotations with measured traffic and visibility only.
    if (
        not baseline["ticks"]
        or baseline["ticks"] % 25
        or any(
            baseline[k] is None or baseline[k] != trial[k]
            for k in ("ticks", "visible", "traffic")
        )
    ):
        return None
    return max((baseline, trial), key=lambda w: w["net"])["price"]


def experiment(db, tick):
    """Evaluate only assigned, completed windows with verified exposure records."""
    windows = db.execute(
        """select asset,start,ticks,visible,traffic,price from experiments
        where start+ticks<=? order by start desc limit 2""",
        (tick,),
    ).fetchall()
    if len(windows) != 2:
        return None
    trial, base = windows
    if trial[0] != base[0] or base[1] + base[2] != trial[1] or trial[-1] == base[-1]:
        return None

    def measure(window):
        asset, start, length, visible, traffic, price = window
        cents, units = db.execute(
            """select sum(cents),sum(units) from cash
            where asset=? and tick>=? and tick<? and kind in ('ground','relay','expense')""",
            (asset, start, start + length),
        ).fetchone()
        return {
            "ticks": length,
            "visible": visible,
            "traffic": traffic,
            "price": price,
            "net": cents,
            "units": units,
        }

    a, b = measure(base), measure(trial)
    preferred = (
        compare(a, b)
        if None not in (a["net"], b["net"], a["units"], b["units"])
        else None
    )
    return {"asset": base[0], "baseline": a, "trial": b, "preferred": preferred}


def pricing(old, market, utility, tick, db):
    before = old.get("tariffs", {})
    now = market["tariffs"]
    changes = (
        {
            k: [before.get(k), now.get(k)]
            for k in sorted(before.keys() | now.keys())
            if before.get(k) != now.get(k)
        }
        if old
        else {}
    )

    def stations(snapshot):
        return {
            d["owner"] + "/" + d["port"]: d["price"] for d in snapshot.get("dishes", [])
        }

    previous, current = stations(old), stations(market)
    measured = experiment(db, tick)
    elasticity = None
    if measured and measured["preferred"] is not None:
        a, b = measured["baseline"], measured["trial"]
        if a["units"] and a["price"]:
            elasticity = (b["units"] / a["units"] - 1) / (b["price"] / a["price"] - 1)
    elapsed = tick - old["tick"] if old else 0
    return {
        "changes": changes,
        "station_changes": {
            k: [previous[k], current[k]]
            for k in previous.keys() & current.keys()
            if previous[k] != current[k]
        },
        "shared_utility_per_tick": (utility - old["shared_utility"]) / elapsed
        if elapsed
        else None,
        "ownership": "Ground rentals controls SaxaVord. Telecom controls no tariffs.",
        "experiment": measured,
        "elasticity": elasticity,
        "lost_demand": None,
        "action": "Observe only. No isolated traffic or receipts.",
    }


def customers(scores, messages, listings, market):
    compute = [
        s["company_id"]
        for s in scores
        if s["company_id"] != US and s["orbital_compute_revenue_usd"] > 0
    ]
    mining = sorted(
        {
            r["company_id"]
            for r in listings
            if r["company_id"] != US
            and re.search(
                r"\b(mining|miner|extraction)\b", r["description"], re.IGNORECASE
            )
        }
    )
    inquiries = {
        m["id"]: m
        for m in messages
        if m["sender_id"] != US
        and (
            m.get("recipient_id") == US
            or re.search(
                r"\b(need|seeking|looking for|buy|want|request|wtb)\b[^.!?\n]{0,90}(?:"
                + TOPIC.pattern
                + ")",
                m["body"],
                re.IGNORECASE,
            )
        )
        and TOPIC.search(m.get("topic", "") + " " + m["body"])
    }
    drafts = {}
    for m in inquiries.values():
        company = m["sender_id"]
        benefit = (
            "A nominal 4.5 PFLOP cluster needs 5,400 kbps of high-gain bandwidth."
            if company in compute
            else "We can compare visible dish fees and backup routes."
        )
        drafts[company] = (
            f"{company}, {benefit} Share your target longitude, ticks and fee ceiling for a 25-tick comparison across {len(market['dishes'])} advertised dishes. Availability requires confirmation."
        )
    return {
        "compute": compute,
        "mining_mentions": mining,
        "inquiries": list(inquiries.values()),
        "drafts": drafts,
        "conversion": None,
    }


def terms(
    delivery=None,
    marginal=None,
    acquisition=None,
    retention=None,
    batna=None,
    target=None,
    alternative=None,
    value=None,
):
    known = None not in (
        delivery,
        marginal,
        acquisition,
        retention,
        batna,
        target,
        alternative,
        value,
    )
    floor = (
        math.floor(delivery + marginal + acquisition + retention + batna) + 1
        if known
        else None
    )
    ceiling = min(alternative, value) if known else None
    return {
        "floor": floor,
        "ceiling": ceiling,
        "target": min(ceiling, max(floor, target))
        if known and ceiling >= floor
        else None,
        "batna": batna,
        "delivery": delivery,
        "marginal": marginal,
        "acquisition": acquisition,
        "retention": retention,
        "alternative": alternative,
        "value": value,
    }


def finance(rows, ticks, tick_ms):
    balances = Counter()
    clients = set()
    units = Counter()
    for kind, cents, customer, count in rows:
        balances[kind] += cents
        if cents > 0 and customer:
            clients.add(customer)
        if count is not None:
            units[kind] += count
    net = sum(balances.values()) / 100
    capex = -balances["capex"] / 100
    revenue = net + capex - balances["expense"] / 100
    rate = revenue / ticks if ticks else None
    return {
        "revenue": revenue,
        "net": net,
        "per_tick": rate,
        "per_minute": rate * 60000 / tick_ms if ticks else None,
        "ground": balances["ground"] / 100,
        "relay": balances["relay"] / 100,
        "commands": units.get("relay"),
        "passes": units.get("ground"),
        "average": revenue / len(clients)
        if clients and all(r[2] for r in rows if r[1] > 0)
        else None,
        "capex": capex,
        "expenses": -balances["expense"] / 100,
        "roi": net / capex if capex else None,
        "payback_ticks": math.ceil(capex * ticks / (net + capex))
        if capex and net + capex > 0 and ticks
        else None,
        "target": TARGET,
        "progress": net / TARGET,
    }


def settle(db, contracts, tick):
    """Only completed buyer-funded licenses in an explicitly assigned portfolio."""
    keys = {"software_license": "program_id", "blueprint_license": "blueprint_id"}
    for row in contracts:
        kind = row["terms"]["kind"]
        if (
            kind not in keys
            or row["status"] != "completed"
            or row["counterparty_id"] != US
            or row["proposer_id"] == US
            or row["payment"] <= 0
            or row["created_tick"] > tick
        ):
            continue
        asset = row["terms"][keys[kind]]
        cents = round(row["payment"] * 100)
        if not cents or not math.isclose(
            cents, row["payment"] * 100, rel_tol=0, abs_tol=1e-6
        ):
            continue
        db.execute(
            """insert or ignore into cash
            select ?,?,asset,'license',?,?,null from allocations
            where kind=? and asset=? and since<=?""",
            (
                "contract/" + row["id"],
                tick,
                cents,
                row["proposer_id"],
                kind,
                asset,
                row["created_tick"],
            ),
        )


def bid_range(ceiling, cost):
    """Whole-dollar asks satisfying both auction limits and 25% markup."""
    minimum = max(math.ceil(ceiling * 35 / 100), math.ceil(cost * 1.25))
    return (minimum, math.floor(ceiling)) if minimum <= ceiling else None


def rfp_watch(rows, tick, cutoff, design):
    """Screen bidding separately from fulfillment. Never treat awards as receipts."""
    details = {}
    for row in rows:
        close = row["bid_deadline_tick"]
        ceiling = row["payout"]
        slack = (
            min(row["deadline_tick"], cutoff) - close - (row.get("sustain_ticks") or 0)
        )
        limits = bid_range(ceiling, 0)
        if row.get("awarded_bidders") or row.get("winners"):
            status = "awarded"
        elif row.get("my_bid") is not None or US in row.get("bids", {}):
            status = "already bid"
        elif tick >= close:
            status = "closed"
        elif slack < 0 or close >= cutoff:
            status = "insufficient time"
        elif row["auction_mode"] != "reverse_auction" or not limits or ceiling <= 0:
            status = "review rules"
        elif tick < row["release_tick"]:
            status = "upcoming"
        else:
            status = "open"
        maximum = ceiling / 1.25
        floor = None
        if design and row["kind"] == "comms_coverage":
            freight = min(
                (
                    q["freight"]
                    for q in design["rideshares"]
                    if q["destination"] == row["target_node"]
                ),
                default=None,
            )
            if freight is not None:
                floor = design["build"] + freight
        details[row["id"]] = {
            "status": status,
            "terms": row,
            "ticks_to_bid": max(0, close - tick),
            "deployment_slack": slack,
            "minimum_ask": limits[0] if limits else None,
            "max_bond": ceiling / 10,
            "max_cost": maximum,
            "dedicated_cost_floor": floor,
            "remaining_cost_budget": maximum - floor if floor is not None else None,
            "profit": None,
        }

    def window(status):
        return sorted(
            (k for k, v in details.items() if v["status"] == status),
            key=lambda k: (details[k]["ticks_to_bid"], -details[k]["max_cost"], k),
        )

    return {"details": details, "open": window("open"), "upcoming": window("upcoming")}


def dashboard(r):
    if "finance" not in r:
        return f"# BnL Telecom · {r['status']}\n\n{r.get('reason', '')}\n"

    def money(value):
        return f"${value:,.2f}" if value is not None else "unknown"

    f = r["finance"]
    lines = [
        f"# BnL Telecom · tick {r['tick']} · {r['status']}",
        f"{r['remaining']:,} ticks left · {US} · read-only",
        f"## {money(f['net'])} realized net of $50M goal ({f['progress']:.3%})",
        f"Attributed {money(f['revenue'])} gross · {money(f['per_tick'])}/tick · {money(f['per_minute'])}/active minute · {money(f['average'])}/customer",
        f"Ground {money(f['ground'])} · {f['passes'] if f['passes'] is not None else 'unknown'} paid passes · relay {money(f['relay'])} · {f['commands'] if f['commands'] is not None else 'unknown'} paid commands",
        f"Capital {money(f['capex'])} · expenses {money(f['expenses'])} · ROI {format(f['roi'], '.1%') if f['roi'] is not None else 'unknown'} · payback {f['payback_ticks'] or 'unknown'} ticks",
        f"Excluded BnL utility total {money(r['shared_utility'])} · change {money(r['pricing']['shared_utility_per_tick'])}/tick. Ground rentals retains SaxaVord.",
        "## Network",
        f"{len(r['health']['assemblies'])} assemblies observed · {len(r['health']['faults'])} faults · {len(r['gaps'])} degraded links · ground status unverified",
        f"{len(r['uncovered_degrees'])} of 360 sampled longitudes outside advertised dish cones. Geometry excludes availability and occultation.",
        f"{len(r['customers']['inquiries'])} relevant messages · {len(r['customers']['compute'])} companies reporting compute revenue · {len(r['negotiations']['shared_pending'])} pending company contracts",
        "## RFP watch",
    ]
    watch = r.get("rfp_watch", {"open": [], "upcoming": [], "details": {}})
    lines.append(
        f"{len(watch['open'])} open · {len(watch['upcoming'])} upcoming · {len(watch['details'])} published. No bids authorized."
    )
    for key in watch["open"] + watch["upcoming"]:
        item = watch["details"][key]
        terms = item["terms"]
        lines.append(
            f"- {key} · {item['status']} · {terms['kind']} at {terms['target_node']} · bid before {terms['bid_deadline_tick']} · ceiling {money(terms['payout'])} · max bond {money(item['max_bond'])} · all-in cost limit {money(item['max_cost'])} at ceiling"
        )
    lines += [
        "## Advertised dish fees per pass",
    ]
    lines.extend(
        f"- {d['port']} · {d['owner']} · {money(d['price'])}"
        for d in sorted(r["dishes"], key=lambda d: d["price"])
    )
    lines.append("## Posted relay fees per command")
    lines.extend(
        f"- {u['node_id']} · {u['company_id']} · {money(u['tariff']['relay_price_per_cmd'])}"
        for u in r["relay_tariffs"]
    )
    lines.extend(
        [
            "## Investment thresholds",
            r["decision"],
            "Option | Build | Reference fee | Break-even sales | Sales at 25% markup\n---|---:|---:|---:|---:",
        ]
    )
    lines.append(
        "\n".join(
            f"{k} | {money(v['costs']['build'])} | {money(v['price'])} | {v['min_sales'] or 'unknown'} | {v['markup_sales'] or 'unknown'}"
            for k, v in r["expansion"].items()
        )
    )
    return "\n\n".join(lines[:-2]) + "\n\n" + lines[-2] + "\n" + lines[-1] + "\n"


def snapshot(api, db, health, header, old):
    def read(path):
        return api.get("/v1/" + path)

    catalog = read("catalog")
    rfp = read("rfps")
    listings = read("p2p/listings")
    contracts = read("p2p/contracts")
    comms = read("comms")
    book = read("market/orderbook")
    stream = read("company/stream?after_seq=0&limit=1000")
    board = read("leaderboard")
    tick = board["tick"]
    if (
        stream["company_id"] != US
        or stream.get("stream_epoch", header["stream_epoch"]) != header["stream_epoch"]
        or stream["has_more"]
        or stream["latest_seq"] < header["latest_seq"]
        or tick < health["tick"]
        or min(x["tick"] for x in (catalog, rfp, listings, contracts, comms, book))
        < health["tick"]
        or stream["current_tick"] < header["current_tick"]
    ):
        return {"status": "blocked", "reason": "inconsistent data"}
    if tick >= health["default_match_ticks"]:
        return {"status": "stop", "reason": "cutoff"}
    if old and tick <= old["tick"]:
        return old if tick == old["tick"] else {"status": "blocked", "reason": "stale"}
    scores = [r["score"] for r in board["leaderboard"]]
    score = next(s for s in scores if s["company_id"] == US)
    # A server restart may retain the same match. Require continuity with
    # the observed BnL baseline and the last committed public score.
    if header["stream_epoch"] != old.get("epoch", 10) and (
        header["latest_seq"] < 5461
        or score.get("name") != "BnL Corp."
        or score["utility_revenue"] < max(45482, old.get("shared_utility", 0))
    ):
        return {"status": "stop", "reason": "match continuity lost"}
    packets = stream["packets"]
    db.executemany(
        "insert or ignore into packets values(?,?,?,?,?)",
        [
            (
                header["stream_epoch"],
                p["seq"],
                p["tick"],
                p["kind"],
                json.dumps(p["data"]),
            )
            for p in packets
            if p["kind"]
            in (
                "telemetry_pulse",
                "dm_received",
                "event",
                "action_receipt",
                "command_queued",
            )
        ],
    )
    pulses = [p["data"] for p in packets if p["kind"] == "telemetry_pulse"]
    assemblies = pulses[-1]["assemblies"] if pulses else []
    messages = comms["messages"] + [
        p["data"] for p in packets if p["kind"] == "dm_received"
    ]
    ports = {p["id"]: p for p in catalog["earth_spaceports"]}
    rows = listings["listings"]
    market = network(rows, rfp["public_utilities"], ports, tick)
    customers_now = customers(scores, messages, rows, market)
    start = old.get("start", tick)
    remaining = health["default_match_ticks"] - tick
    settle(db, contracts["contracts"], tick)
    cash = finance(
        db.execute("select kind,cents,customer,units from cash").fetchall(),
        tick - start,
        health["tick_ms"],
    )
    utility = score["utility_revenue"]
    plan = engineering(catalog, ports, market, rows, remaining)
    watch = rfp_watch(
        rfp["rfps"], tick, health["default_match_ticks"], plan["designs"].get("relay")
    )
    opportunities = [
        watch["details"][key]["terms"]
        for key in watch["open"]
        if watch["details"][key]["terms"]["kind"] == "comms_coverage"
    ]
    partnerships = [
        r
        for r in rfp["consortiums"]
        if any(l["kind"] == "relay_coverage" for l in r.get("legs", []))
    ]
    pending = [
        c
        for c in contracts["contracts"]
        if c["status"] not in ("expired", "completed", "cancelled", "defaulted")
        and US in (c["proposer_id"], c["counterparty_id"])
    ]
    return dict(
        status="stop" if cash["net"] >= TARGET else "observe",
        tick=tick,
        start=start,
        remaining=remaining,
        epoch=header["stream_epoch"],
        seq=stream["latest_seq"],
        missed_stream=bool(old and old["seq"] + 1 < stream.get("min_available_seq", 0)),
        company=score,
        shared_utility=utility,
        finance=cash,
        asset_net=dict(
            db.execute("select asset,sum(cents)/100.0 from cash group by asset")
        ),
        pricing=pricing(old, market, utility, tick, db),
        customers=customers_now,
        negotiations=terms()
        | {
            "shared_pending": pending,
            "relay_rfps": opportunities,
            "consortiums": partnerships,
        },
        activity=dict(
            Counter(r["node_id"] for r in book["orders"] + book["recent_trades"])
        ),
        health={
            "assemblies": assemblies,
            "ground": "Operational status unknown",
            "weather": pulses[-1].get("home_weather") if pulses else None,
            "faults": [
                a["assembly_id"]
                for a in assemblies
                if a.get("has_fault") or a.get("alive") is False
            ],
        },
        gaps=[
            a["assembly_id"]
            for a in assemblies
            if a.get("link_tier") in ("low_rate_beacon", "occluded_blackout")
        ],
        **market,
        rfp_watch=watch,
        new_rfps=[
            key
            for key in watch["open"]
            if key not in old.get("rfp_watch", {}).get("open", [])
        ],
        **plan,
    )


def cycle(api, db):
    db.executescript("""
    create table if not exists cycles(tick integer primary key, report text not null);
    create table if not exists packets(epoch integer,seq integer,tick integer,kind text,data text,primary key(epoch,seq));
    create table if not exists experiments(asset text not null,start integer primary key,
        ticks integer check(ticks>0),visible integer check(visible between 1 and ticks),
        traffic integer check(traffic>0),price real check(price>=0));
    create table if not exists allocations(kind text,asset text,since integer not null,primary key(kind,asset));
    create table if not exists cash(
        proof text primary key not null, tick integer not null, asset text not null,
        kind text not null,cents integer not null, customer text,units integer,
        check((kind in ('relay','ground','license','service') and cents>0)
           or (kind in ('capex','expense') and cents<0)));
    """)
    old = json.loads(
        next(
            db.execute("select report from cycles order by tick desc limit 1"), ["{}"]
        )[0]
    )
    health = api.get("/v1/health")
    event = api.get("/v1/event")
    me = api.get("/v1/company/whoami")
    if me["company_id"] != US:
        return {"status": "blocked", "reason": "company"}
    if (
        health["world_id"] != "cislunar_nea"
        or health["status"] in ("ended", "finished")
        or event["date"] != "December 12, 2026"
        or health["tick"]
        >= min(health["default_match_ticks"], event["default_match_ticks"])
    ):
        return {"status": "stop", "reason": "world, match or cutoff"}
    if health["paused"] or event["paused"]:
        return {"status": "paused"}
    if (
        health["status"] != "ok"
        or health["default_match_ticks"] != event["default_match_ticks"]
    ):
        return {"status": "blocked", "reason": "status"}
    header = api.hello()
    if header["kind"] != "hello" or header["company_id"] != US:
        return {"status": "blocked", "reason": "stream identity"}
    if header["stream_epoch"] < old.get("epoch", 10) or health["tick"] < 4661:
        return {"status": "stop", "reason": "match changed"}
    if (
        old
        and header["current_tick"] < old["tick"]
        and header["latest_seq"] < old["seq"]
    ):
        return {"status": "stop", "reason": "clock and stream reset"}
    if header["current_tick"] < health["tick"] or header["latest_seq"] < old.get(
        "seq", 0
    ):
        return {"status": "blocked", "reason": "stale"}
    report = snapshot(api, db, health, header, old)
    if "finance" in report:
        db.execute(
            "insert or ignore into cycles values(?,?)",
            (report["tick"], json.dumps(report)),
        )
    return report


def run(api, root=ROOT):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    with (root / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        stop = root / "STOP"
        if stop.exists():
            return {"status": "stop", "reason": stop.read_text()}
        with closing(sqlite3.connect(root / "ledger.sqlite")) as db, db:
            report = cycle(api, db)
        temp = root / "dashboard.tmp"
        temp.write_text(json.dumps(report, indent=2))
        temp.replace(root / "dashboard.json")
        temp.write_text(dashboard(report))
        temp.replace(root / "dashboard.md")
        if report["status"] == "stop":
            stop.write_text(report.get("reason", "profit target"))
        return report


if __name__ == "__main__":
    os.umask(0o077)
    with closing(Reader(token())) as client:
        result = run(client)
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "status",
                    "reason",
                    "tick",
                    "finance",
                    "pricing",
                    "new_rfps",
                    "missed_stream",
                    "gaps",
                )
                if k in result
            }
        )
    )
