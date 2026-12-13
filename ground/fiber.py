"""Read-only ZBLAN production and customer screen. No order submission."""

import json
import math
from contextlib import closing

from .rareearths import token
from .semiconductors import (
    INTERNAL,
    US,
    WORLD,
    Reader,
    export,
    manufacturing,
    procurement,
)

PRODUCT = "zblan_fiber"
INPUTS = {"refined_rare": 0.45, "silicon": 0.7}
OUTPUT = 0.6


def ceiling(gross, fee):
    """Max non-sale costs for profit >= 100 * (other costs + sale fee)."""
    return math.floor((gross / 101 - gross * fee) * 100) / 100


def earth(base, supply, capacity):
    gross = export(base, OUTPUT, supply, capacity)
    return {"gross": round(gross, 2), "all_cost_limit": ceiling(gross, 0)}


def market(orders, tick, fee):
    bids, asks = [], []
    for o in orders:
        if (
            o["company_id"] in INTERNAL
            or o["expires_tick"] <= tick
            or not o["remaining_qty"] > 0
            or not o["limit_price"] > 0
        ):
            continue
        if o["side"] == "sell" and o["commodity"] in INPUTS:
            asks.append(o)
        if o["side"] == "buy" and o["commodity"] == PRODUCT:
            qty = min(OUTPUT, o["remaining_qty"])
            bids.append(
                dict(
                    o,
                    covered_t=qty,
                    other_cost_limit=ceiling(qty * o["limit_price"], fee),
                )
            )
    return {
        "bids": sorted(bids, key=lambda b: -b["limit_price"]),
        "sources": procurement(asks, fee, INPUTS),
    }


def leads(messages):
    return list(
        {
            m["id"]: m
            for m in messages
            if m["sender_id"] not in INTERNAL
            and m.get("recipient_id") in (None, US)
            and any(
                k in (m["topic"] + " " + m["body"]).lower()
                for k in (
                    "zblan",
                    "bnl fiber",
                    "optical fiber",
                    "reentry haulage",
                    "shared cargo",
                    "return quote",
                    "return haulage",
                    "re-entry quote",
                )
            )
        }.values()
    )


def scan(api):
    def get(path):
        return api.get("/v1/" + path)

    health = get("health")
    if (
        health["world_id"] != WORLD
        or health["paused"]
        or health["status"] != "ok"
        or health["tick"] >= health["default_match_ticks"]
        or get("company/whoami")["company_id"] != US
    ):
        raise ValueError("Inactive match or unexpected company/world")
    catalog = get("catalog")
    recipe = next(r for r in catalog["recipes"] if r["id"] == "zblan_optical_fiber")
    if (
        recipe["inputs"] != INPUTS
        or recipe["outputs"] != {PRODUCT: OUTPUT}
        or recipe["required_module"] != "shipyard_core"
        or not recipe["vibration_sensitive"]
    ):
        raise ValueError("Review changed recipe")
    scores = [r["score"] for r in get("leaderboard")["leaderboard"]]
    contracts = get("p2p/contracts")["contracts"]
    tenders = get("rfps")["rfps"]
    messages = get("comms")["messages"]
    stream = get("company/stream?after_seq=0&limit=1000")
    messages.extend(p["data"] for p in stream["packets"] if p["kind"] == "dm_received")
    book = get("market/orderbook")
    tick = book["tick"]
    sector = book["macro_economy"]["sectors"]["zero_g_manufacturing"]
    base = catalog["spot_prices_earth"][PRODUCT]
    factory = manufacturing(catalog, recipe)
    return dict(
        tick=tick,
        catalog_tick=catalog["tick"],
        company=US,
        shipyard_deployed=next(
            s["vacuum_shipyard_deployed"] for s in scores if s["company_id"] == US
        ),
        yard_owners=[
            s["name"]
            for s in scores
            if s["vacuum_shipyard_deployed"] and s["company_id"] not in INTERNAL
        ],
        kit=factory,
        zero_risk_candidates=[
            n["id"]
            for n in catalog["nodes"]
            if factory
            and n["kind"] == "orbital"
            and n["id"] != "sun"
            and n["gravity_ms2"]
            == n["orbital_debris_t"]
            == n["collision_risk_pct"]
            == 0
            and n["solar_flux"] >= factory["min_solar_flux"]
        ],
        earth_reference=base,
        conditional_on_physical_return=earth(
            base, sector["tick_world_supply"], sector["demand_capacity"]
        ),
        inquiries=leads(messages),
        proposals=[
            c
            for c in contracts
            if c["counterparty_id"] == US
            and c["proposer_id"] not in INTERNAL
            and c["status"] == "proposed"
            and c["deadline_tick"] > tick
            and c["terms"].get("commodity") == PRODUCT
        ],
        tenders=[
            r
            for r in tenders
            if r["commodity"] == PRODUCT
            and r["release_tick"] <= tick < r["bid_deadline_tick"]
        ],
        **market(book["orders"], tick, book["clearing_fee_bps"] / 10000),
    )


if __name__ == "__main__":
    with closing(Reader(token())) as api:
        print(json.dumps(scan(api), indent=2))
