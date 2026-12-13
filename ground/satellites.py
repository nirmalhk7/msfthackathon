"""BnL Corp. satellite desk. Live actions cover blueprints, offers and license sales."""

import json
import math
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .rareearths import token
from .station import API, margin

US = "co-36910"
LEDGER = Path(f".cache/{US}-satellites.sqlite")
PORT = "earth_saxavord"
LIMIT = 600_000
DESIGNS = {
    "Solar": ["solar_power_transmitter", "battery_bank", "radiator"],
    "Dual": ["solar_power_transmitter"] * 2 + ["radiator"],
    "Compute": ["compute_cluster"]
    + ["solar_array"] * 3
    + ["battery_bank", "radiator", "radiator"],
}


def active(health, company):
    return (
        company == US
        and health["world_id"] == "cislunar_nea"
        and health["tick"] < health["default_match_ticks"]
        and not health["paused"]
    )


def build(catalog, name):
    port = next(p for p in catalog["earth_spaceports"] if p["id"] == PORT)
    parts = {p["kind"]: p for p in catalog["modules"]}
    modules = DESIGNS[name]
    items = [parts[k] for k in ["frame_orbital", *modules]]

    def total(key):
        return sum(p[key] for p in items)

    if (
        len(modules) > items[0]["slot_capacity"]
        or total("heat_gen_kw") > total("heat_reject_kw")
        or total("power_gen_kw") <= total("power_draw_kw")
    ):
        raise ValueError("Insufficient slots, cooling or power")
    return {
        "cost": math.ceil(
            round(total("import_cost") * port["manufacturing_cost_mult"], 6)
        ),
        "tonnes": round(total("mass_t"), 3),
        "modules": modules,
        "net_kw": total("power_gen_kw") - total("power_draw_kw"),
    }


def cash_quote(cost, extras, cash):
    if min(cost, extras, cash) < 0 or cost + extras > cash:
        return None
    return math.ceil((cost + extras) * 1.25)


def deployment_status(receipts, compute_revenue):
    # Only the first producer of each type can use its sector's initial receipts.
    # Additional units require separately attributed income.
    earned = {}
    pending = 0
    for name, pack, proof in [
        ("solar", "single-pack", 0),
        ("compute", "compute-pack", compute_revenue),
    ]:
        deployment = receipts.get(name + "-deploy", {})
        if deployment.get("ok"):
            earned[deployment["created_id"]] = proof
        elif receipts.get(pack, {}).get("ok"):
            pending += 1
    return earned, pending


def quote(cost, extras, committed):
    if min(cost, extras, committed) < 0 or cost + extras + committed > LIMIT:
        return None
    return math.ceil((cost + extras) * 1.25)


def carriers(rows, tonnes):
    leads = []
    for row in rows:
        if (
            row["service_kind"] != "launch_rideshare"
            or not row.get("destination_node")
            or row["capacity"] < tonnes
            or row["company_id"] == US
        ):
            continue
        minimum = re.search(
            r"(\d+(?:\.\d+)?)\s*t\s*min", row["description"], re.IGNORECASE
        )
        if minimum and float(minimum[1]) > tonnes:
            continue
        leads.append(
            {
                "id": row["id"],
                "carrier": row["company_id"],
                "capacity_units": math.floor(row["capacity"] / tonnes),
                "origin": row["node_id"],
                "destination": row["destination_node"],
                "freight": math.ceil(row["unit_price"] * tonnes),
                "terms": row["description"],
            }
        )
    return sorted(leads, key=lambda item: item["freight"])


def delivery_quotes(rows, ports, design, cash):
    """Estimate one unit built at home, transferred unpacked, then repacked."""
    locations = {
        p["id"]: (math.radians(p["lat_deg"]), math.radians(p["lon_deg"])) for p in ports
    }
    lat, lon = locations[PORT]
    quotes = []
    for offer in carriers(rows, design["tonnes"]):
        if offer["origin"] not in locations:
            continue
        dest_lat, dest_lon = locations[offer["origin"]]
        h = (
            math.sin((dest_lat - lat) / 2) ** 2
            + math.cos(lat) * math.cos(dest_lat) * math.sin((dest_lon - lon) / 2) ** 2
        )
        km = 2 * 6371 * math.asin(math.sqrt(min(1, h)))
        surface = math.ceil(km * 0.08 * design["tonnes"])
        extras = surface + offer["freight"]
        quotes.append(
            {
                **offer,
                "surface": surface,
                "estimated_cost": design["cost"] + extras,
                "minimum_sale": cash_quote(design["cost"], extras, cash),
            }
        )
    return sorted(quotes, key=lambda item: item["estimated_cost"])


def portfolio(listings, receipts):
    """Only BnL assets with verified ownership and an active public price."""
    assets = {}
    for listing in listings:
        if listing["company_id"] != US or listing["service_kind"] != "software_license":
            continue

        def discounted(name, listing=listing):
            proof = receipts.get("license-v3-" + name, {})
            return proof.get("ok") and proof.get("created_id") == listing["id"]

        def mentions(asset, listing=listing):
            return re.search(r"\b" + re.escape(asset) + r"\b", listing["description"])

        promo = receipts.get("license-v4-Avoid", {})
        if (
            promo.get("ok")
            and promo.get("created_id") == listing["id"]
            and mentions("edge-39541")
        ):
            # The $4,000 offer prices additional copies. The $4,500 qualification
            # expense was paid once and does not recur on license delivery.
            assets[("software_license", "edge-39541")] = (
                max(4000, listing["unit_price"]),
                0,
            )
        elif (listing["id"] == "lst-39544" or discounted("Avoid")) and mentions(
            "edge-39541"
        ):
            # BnL's six avoid-* qualification receipts at $750 each.
            assets[("software_license", "edge-39541")] = (
                max(5625 if discounted("Avoid") else 8900, listing["unit_price"]),
                4500,
            )
        for name in DESIGNS:
            design = receipts.get("design-" + name, {})
            publication = receipts.get("license-v2-" + name, {})
            bp = design.get("created_id")
            if (
                design.get("ok")
                and bp
                and (
                    discounted(name)
                    or (
                        publication.get("ok")
                        and publication.get("created_id") == listing["id"]
                    )
                )
                and mentions(bp)
            ):
                # Licensing an existing design requires no manufacture or freight.
                assets[("blueprint_license", bp)] = (
                    max(999 if discounted(name) else 6000, listing["unit_price"]),
                    0,
                )
    return assets


def evaluate_deal(contract, inventory, tick):
    terms = contract["terms"]
    kind = terms["kind"]
    field = {"software_license": "program_id", "blueprint_license": "blueprint_id"}.get(
        kind
    )
    asset = terms.get(field)
    amount = contract["payment"]
    report = {
        "id": contract["id"],
        "kind": kind,
        "sign": False,
        "revenue": 0,
        "payment": amount,
        "deadline": contract["deadline_tick"],
        "status": contract["status"],
    }
    if (
        contract["counterparty_id"] != US
        or contract["proposer_id"] in {US, "co-40217"}
        or not contract["proposer_id"]
        or not contract["id"].startswith("p2p-")
    ):
        return report | {"reason": "Not an external buyer paying BnL"}
    if type(amount) not in (int, float) or not math.isfinite(amount) or amount <= 0:
        return report | {"reason": "Invalid payment"}
    if not field:
        return report | {"reason": "Delivery capacity and total cost unverified"}
    if set(terms) != {"kind", field} or (kind, asset) not in inventory:
        return report | {"reason": "No matching BnL license for sale"}
    asking, cost = inventory[kind, asset]
    minimum = max(asking, math.ceil(cost * 125) / 100)
    report.update(
        asset=asset, cost=cost, minimum=minimum, profit=round(amount - cost, 2)
    )
    if contract["status"] != "proposed":
        return report | {"reason": contract["status"]}
    if contract["deadline_tick"] <= tick + 1:
        return report | {"reason": "Insufficient time to settle"}
    if amount < minimum or amount <= cost:
        return report | {"reason": "Below asking price or 25% markup"}
    return report | {"sign": True, "reason": "Buyer-funded, deliverable license"}


def sales(contracts, prices, tick):
    inventory = {("blueprint_license", bp): (price, 0) for bp, price in prices.items()}
    return [c["id"] for c in contracts if evaluate_deal(c, inventory, tick)["sign"]]


def sign_deals(contracts, inventory, tick, ledger, submit):
    results = []
    for c in contracts:
        report = evaluate_deal(c, inventory, tick)
        key = "license-" + c["id"]
        if report["sign"]:
            action = {"kind": "accept_p2p_contract", "contract_id": c["id"]}
            receipt = once(
                ledger, key, lambda key=key, action=action: submit(key, action, "")
            )
            report["acceptance_receipt"] = receipt["summary"]
        elif c["status"] == "completed" and "asset" in report:
            report["revenue"] = c["payment"]
        results.append(report)
    return results


def once(path, key, send):
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS actions(name TEXT PRIMARY KEY,receipt TEXT)"
            )
            first = db.execute(
                "INSERT OR IGNORE INTO actions VALUES (?,NULL)", (key,)
            ).rowcount
        if first:
            receipt = send()
            with db:
                db.execute(
                    "UPDATE actions SET receipt=? WHERE name=?",
                    (json.dumps(receipt), key),
                )
        else:
            data = db.execute(
                "SELECT receipt FROM actions WHERE name=?", (key,)
            ).fetchone()[0]
            if not data:
                raise RuntimeError(
                    f"Unconfirmed action {key}, review stream before continuing"
                )
            receipt = json.loads(data)
        if not receipt["ok"]:
            raise RuntimeError(receipt["summary"])
        return receipt
    finally:
        db.close()


def products(name, design, blueprint):
    purpose = {
        "Dual": "Two transmitters. Orbital shipyard required.",
        "Solar": "Solar transmitter, battery and radiator.",
        "Compute": "Compute cluster, 3 arrays, battery and 2 radiators.",
    }[name]
    kit = (
        ""
        if name != "Solar"
        else f" Custom kit from ${quote(design['cost'], 0, 0)} at SaxaVord. Launch extra."
    )
    return {
        "kind": "publish_service_listing",
        "service_kind": "software_license",
        "node_id": "earth",
        "unit_price": 6000,
        "capacity": 20,
        "description": f"BnL Corp. satellites {name} {blueprint}, {design['tonnes']}t. {purpose} Propose blueprint_license for $6000.{kit}",
    }


def open_rfps(rows, tick):
    return [
        r
        for r in rows
        if r["release_tick"] <= tick < r["bid_deadline_tick"]
        and not r.get("my_bid")
        and not r.get("winners")
    ]


def outlook(sector, output, cost, ticks):
    full = margin(sector, output, ticks, 0, cost)
    gross = full["gross_per_connected_tick"]
    return {
        "gross_per_productive_tick": gross,
        "hardware_payback_ticks": math.ceil(cost / gross) if gross else None,
        "full_uptime_freight_headroom": full["available_for_launch"],
        "half_uptime_freight_headroom": margin(sector, output, ticks // 2, 0, cost)[
            "available_for_launch"
        ],
    }


def receipt_for(packets, prefix):
    rows = [p["data"] for p in packets if p["kind"] == "action_receipt"]
    if len(rows) == 1 and (
        not rows[0]["ok"] or (rows[0].get("created_id") or "").startswith(prefix)
    ):
        return rows[0]
    return None


def operate(designs, contracts, tick, submit):
    prices = {}
    for name, design in designs.items():
        bp = submit(
            "design-" + name,
            {
                "kind": "register_blueprint",
                "name": "BnLSat-" + name,
                "frame": "frame_orbital",
                "modules": design["modules"],
            },
            "bp-",
        )["created_id"]
        offer = products(name, design, bp)
        submit("license-v2-" + name, offer, "lst-")
        prices[bp] = offer["unit_price"]
    accepted = []
    for contract in sales(contracts, prices, tick):
        submit(
            "license-" + contract,
            {"kind": "accept_p2p_contract", "contract_id": contract},
            "",
        )
        accepted.append(contract)
    return {"licenses": prices, "accepted": accepted}


def parent_account(api):
    me = api.get("/v1/company/whoami")
    if me.get("company_id") != US or me.get("home_spaceport_id") != PORT:
        raise RuntimeError(
            f"Expected BnL Corp. ({US}) at {PORT}. Check SPACERACE_API_TOKEN."
        )
    return me


def send(api, key, action, prefix):
    me = parent_account(api)
    if not active(api.get("/v1/health"), me["company_id"]):
        raise RuntimeError("Inactive match")
    seq = me["stream_latest_seq"]
    result = api.post(
        "/v1/company/actions",
        {"actions": [action], "idempotency_key": "bnlsat-" + US + "-" + key},
    )
    if result.get("queued") != 1 or result.get("company_id") != US:
        raise RuntimeError("Queue outcome unknown")
    for _ in range(12):
        time.sleep(1)
        page = api.get(f"/v1/company/stream?after_seq={seq}&limit=200")
        receipt = receipt_for(page["packets"], prefix)
        if receipt:
            print(key, receipt, flush=True)
            return receipt
    raise RuntimeError("Receipt unresolved")


TARGET = 400


def fleet(rows, earnings, orbits, pending):
    tracked = {
        a["assembly_id"]: a
        for a in rows
        if a["assembly_id"] in earnings
        or re.fullmatch(r"bnl-geo-power-(?:geo)?\d+", a.get("label") or "")
    }
    retained = {
        key: a["node_id"]
        for key, a in tracked.items()
        if a.get("health", 0) > 0.05
        and a.get("in_transit") is False
        and a.get("node_id") in orbits
    }
    verified = {key: node for key, node in retained.items() if earnings.get(key, 0) > 0}
    return {
        "retained": len(retained),
        "verified": len(verified),
        "orbits": sorted(set(verified.values())),
        "launch_slots": max(0, TARGET - len(tracked) - pending),
    }


def performance(packets, cost, assembly_id, start_tick):
    pulses = [
        p for p in packets if p["kind"] == "telemetry_pulse" and p["tick"] >= start_tick
    ]
    if not pulses:
        return None
    first, last = pulses[0], pulses[-1]
    elapsed = last["tick"] - first["tick"]
    revenue = last["data"]["beamed_power_revenue_usd"]
    rate = (
        (revenue - first["data"]["beamed_power_revenue_usd"]) / elapsed
        if elapsed
        else 0
    )
    return {
        "gross_per_tick": round(rate, 2),
        "sample_ticks": elapsed,
        "remaining_payback_ticks": math.ceil(max(0, cost - revenue) / rate)
        if rate > 0
        else None,
        "satellite": next(
            (a for a in last["data"]["assemblies"] if a["assembly_id"] == assembly_id),
            None,
        ),
    }


def leads(messages):
    result = []
    for m in messages:
        if m.get("sender_id") == US:
            continue
        text = f"{m.get('topic')} {m.get('body')}".lower()
        text = re.sub(
            r"\b(?:seeking|looking for|need) (?:a |an )?(?:buyer|customer)s?\b",
            "",
            text,
        )
        if re.search(
            r"\b(wtb|buying|need|seeking|looking for|wanted)\b", text
        ) and re.search(
            r"\b(?:satellites?|power|compute|relays?|solar|blueprints?|comms)\b", text
        ):
            result.append(m)
    return result


def spending(receipts, fees):
    return sum(fees) + sum(
        int(m[1])
        for r in receipts.values()
        if r.get("ok") and (m := re.search(r"for \$(\d+)", r["summary"]))
    )


def pending_geo_kits(db, epoch, packets):
    """Keep a maintenance slot reserved across replay windows and ID changes."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS geo_kits(epoch INTEGER, kit TEXT, deployed INTEGER, PRIMARY KEY(epoch,kit))"
    )
    for packet in packets:
        if packet["kind"] != "action_receipt" or not packet["data"].get("ok"):
            continue
        summary = packet["data"].get("summary", "")
        pack = re.match(
            r"repacked 'bnl-geo-power-(?:geo)?\d+' \(asm-\d+\) into kit (kit-\d+)\b",
            summary,
        )
        deploy = re.match(r"deployed kit (kit-\d+) as ", summary)
        if pack or deploy:
            db.execute(
                "INSERT INTO geo_kits VALUES(?,?,?) ON CONFLICT(epoch,kit) "
                "DO UPDATE SET deployed=MAX(deployed,excluded.deployed)",
                (epoch, (pack or deploy)[1], int(bool(deploy))),
            )
    return db.execute(
        "SELECT COUNT(*) FROM geo_kits WHERE epoch=? AND deployed=0", (epoch,)
    ).fetchone()[0]


def inbox(path, stream, messages, tick, tick_ms):
    """Bridge short public and private replay windows between market reviews."""
    if stream["company_id"] != US:
        raise ValueError("Wrong company stream")
    epoch = stream.get("stream_epoch")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.touch(mode=0o600, exist_ok=True)
    private = [p["data"] for p in stream["packets"] if p["kind"] == "dm_received"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS reviews(epoch INTEGER PRIMARY KEY,tick INTEGER)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS inbox(epoch INTEGER,id TEXT,received INTEGER,direct INTEGER,raw TEXT,PRIMARY KEY(epoch,id))"
        )
        if epoch is None:
            # Some live servers omit the epoch. Keep a separate local sequence.
            db.execute(
                "CREATE TABLE IF NOT EXISTS clock(id INTEGER PRIMARY KEY,epoch INTEGER,tick INTEGER)"
            )
            clock = db.execute("SELECT epoch,tick FROM clock WHERE id=1").fetchone()
            epoch = -1 if not clock else clock[0] - int(tick < clock[1])
            db.execute("INSERT OR REPLACE INTO clock VALUES(1,?,?)", (epoch, tick))
        row = db.execute("SELECT tick FROM reviews WHERE epoch=?", (epoch,)).fetchone()
        review = not row or (tick - row[0]) * tick_ms >= 120000
        cutoff = db.execute("SELECT COALESCE(MAX(rowid),0) FROM inbox").fetchone()[0]
        for direct, items in [(True, private), (False, leads(messages))]:
            for item in items:
                if item.get("sender_id") == US or item.get("recipient_id") not in (
                    None,
                    US,
                ):
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?)",
                    (epoch, item["id"], tick, direct, json.dumps(item)),
                )
        result = {"review": review, "direct": [], "buyer_leads": []}
        result["pending_geo_kits"] = pending_geo_kits(db, epoch, stream["packets"])
        if review:
            db.execute("INSERT OR REPLACE INTO reviews VALUES(?,?)", (epoch, tick))
        for direct, raw in db.execute(
            "SELECT direct,raw FROM inbox WHERE epoch=? AND (rowid>? OR (? AND received>=?)) ORDER BY rowid",
            (epoch, cutoff, review, row[0] if row else tick),
        ):
            result["direct" if direct else "buyer_leads"].append(json.loads(raw))
        return result


def catalog_receipts(ledger):
    receipts = {}
    if ledger.is_file():
        with closing(
            sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            receipts = {
                key: json.loads(data)
                for key, data in db.execute(
                    "SELECT name,receipt FROM actions WHERE receipt IS NOT NULL"
                )
            }
    return receipts


def trade_cycle(api, health):
    """Accept external buyer-funded sales only. Never issue proposals or spend."""
    LEDGER.parent.mkdir(exist_ok=True)
    inventory = portfolio(
        api.get("/v1/p2p/listings")["listings"], catalog_receipts(LEDGER)
    )
    page = api.get("/v1/p2p/contracts")
    tick = page["tick"]
    candidates = {c["id"]: c for c in page["contracts"]}
    # A repeat-copy promotion cannot absorb the original qualification expense
    # until a completed external sale has covered it with the required markup.
    defense = ("software_license", "edge-39541")
    if defense in inventory and inventory[defense][1] == 0:
        recovered = any(
            c["status"] == "completed"
            and c["terms"] == {"kind": defense[0], "program_id": defense[1]}
            and evaluate_deal(c, inventory, tick).get("profit", 0) >= 5625
            for c in candidates.values()
        )
        if not recovered:
            inventory[defense] = (inventory[defense][0], 4500)

    def accept(key, action, prefix):
        current = api.get("/v1/p2p/contracts")
        cid = action["contract_id"]
        fresh = next((c for c in current["contracts"] if c["id"] == cid), None)
        if (
            fresh != candidates[cid]
            or current["tick"] + 1 >= health["default_match_ticks"]
            or not evaluate_deal(fresh, inventory, current["tick"])["sign"]
        ):
            raise RuntimeError(f"Terms changed or deadline passed for {cid}")
        return send(api, key, action, prefix)

    decisions = sign_deals(candidates.values(), inventory, tick, LEDGER, accept)
    if any(d["sign"] for d in decisions):
        updated = api.get("/v1/p2p/contracts")
        final = {c["id"]: c for c in updated["contracts"]}
        for decision in decisions:
            row = final.get(decision["id"])
            if decision["sign"] and row:
                original = candidates[decision["id"]]
                if all(
                    row[k] == original[k]
                    for k in ("proposer_id", "counterparty_id", "terms", "payment")
                ):
                    decision["status"] = row["status"]
                    if row["status"] == "completed":
                        decision["revenue"] = row["payment"]
    return decisions


def cycle(api, live, watch=False, sign=False):
    health = api.get("/v1/health")
    me = parent_account(api)
    if not active(health, me["company_id"]):
        print(health)
        return
    deals = trade_cycle(api, health) if sign else []
    messages = api.get("/v1/comms")["messages"]
    stream = api.get("/v1/company/stream?after_seq=0&limit=1000")
    report = None
    if watch:
        report = inbox(
            LEDGER.with_name(f"{US}-satellite-inbox.sqlite"),
            stream,
            messages,
            me["tick"],
            health["tick_ms"],
        )
        if not report["review"]:
            print(
                json.dumps(
                    {
                        "tick": me["tick"],
                        "company_id": US,
                        "company": me["name"],
                        "home": PORT,
                        "deals": deals,
                        **report,
                    }
                )
            )
            return
    catalog = api.get("/v1/catalog")
    listings = api.get("/v1/p2p/listings")["listings"]
    book = api.get("/v1/market/orderbook")
    contracts = api.get("/v1/p2p/contracts")["contracts"]
    rfps = api.get("/v1/rfps")
    pulses = [p["data"] for p in stream["packets"] if p["kind"] == "telemetry_pulse"]
    # Each revenue sector has one producer at first deployment. Preserve individual
    # proof before additional producers join, never credit later units by aggregate.
    ledger = LEDGER
    receipts = catalog_receipts(ledger)
    fees = [
        json.loads(path.read_text())[1]["fee_charged_usd"]
        for pattern in (f"{US}-satellites-stand-*.json",)
        for path in ledger.parent.glob(pattern)
        if path.stat().st_size
    ]
    earnings, pending = deployment_status(receipts, me["orbital_compute_revenue_usd"])
    if report is not None:
        pending += report["pending_geo_kits"]
    status = (
        fleet(
            pulses[-1]["assemblies"],
            earnings,
            {n["id"] for n in catalog["nodes"] if n["kind"] == "orbital"},
            pending,
        )
        if pulses
        else None
    )
    tick = me["tick"]
    remaining = health["default_match_ticks"] - tick
    sectors = book["macro_economy"]["sectors"]
    designs = {name: build(catalog, name) for name in DESIGNS}
    print(
        json.dumps(
            {
                "tick": tick,
                "remaining": remaining,
                "cash": me["cash_usd"],
                "nev": me["net_economic_value"],
                "energy": me["beamed_power_revenue_usd"],
                "compute": me["orbital_compute_revenue_usd"],
                "build_boundary_seconds": health["tick_ms"] / 1000,
                "open_rfps": open_rfps(rfps["rfps"], rfps["tick"]),
                "consortiums": rfps.get("consortiums", []),
                "buyer_leads": report["buyer_leads"] if report else leads(messages),
                "fleet": status,
                "direct": report["direct"]
                if report
                else [
                    p["data"] for p in stream["packets"] if p["kind"] == "dm_received"
                ],
                "company_id": me["company_id"],
                "company": me["name"],
                "home": me["home_spaceport_id"],
                "orbital_assets": [
                    a
                    for a in pulses[-1]["assemblies"]
                    if a.get("node_id")
                    in {n["id"] for n in catalog["nodes"] if n["kind"] == "orbital"}
                ]
                if pulses
                else [],
                "deals": deals,
                "pending_kits": pending,
                "debt": pulses[-1]["credit_debt"] if pulses else None,
                "recorded_spending": spending(receipts, fees),
                "competing_asks": [
                    [r["id"], r["unit_price"]]
                    for r in listings
                    if r["company_id"] != US
                    and r["service_kind"] == "software_license"
                    and re.search(
                        "satellite|solar|compute", r["description"], re.IGNORECASE
                    )
                ],
                "offers": [
                    c
                    for c in contracts
                    if c["status"] == "proposed" and c["deadline_tick"] > tick
                ],
                "listings": [r["id"] for r in listings if r["company_id"] == US],
            }
        )
    )
    for name, design in designs.items():
        solar = name != "Compute"
        if name == "Dual":
            continue
        sector = sectors["beamed_energy" if solar else "orbital_compute"]
        output = design["net_kw"] * 8.64 * 0.62 / 1000 if solar else 4.5
        print(
            json.dumps(
                dict(
                    design=name,
                    **design,
                    kit_floor=cash_quote(design["cost"], 0, me["cash_usd"]),
                    unconfirmed_carriers=delivery_quotes(
                        listings, catalog["earth_spaceports"], design, me["cash_usd"]
                    ),
                    full_output_ceiling=outlook(
                        sector, output, design["cost"], max(0, remaining - 1)
                    ),
                )
            )
        )
    if live:
        ledger.parent.mkdir(exist_ok=True)

        def submit(key, action, prefix):
            return once(ledger, key, lambda: send(api, key, action, prefix))

        print(operate(designs, contracts, tick, submit))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--watch", action="store_true")
    parser.add_argument(
        "--sign",
        action="store_true",
        help="Accept profitable buyer-funded licenses, without publishing offers",
    )
    args = parser.parse_args()
    if args.live and args.sign:
        parser.error("Use --sign separately from --live")
    api = API(token())
    try:
        cycle(api, args.live, args.watch, args.sign)
    finally:
        api.close()
