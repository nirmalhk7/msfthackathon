"""Private Mining engineering, pricing and processing screens. No network access."""

import math

from . import lab
from .rareearths import positive
from .semiconductors import export


def exports(market, prices):
    """One tonne physically returned. Integrate the rare metals curve once."""
    # Catalog PGM spot is the sector clearing price. All three share its
    # discount. Recover base prices before integrating against current supply.
    scale = market["base_price_usd"] / prices["pgms"]
    rows = {}
    for k in ("pgms", "refined_rare", "thorium_isotopes"):
        gross = export(
            prices[k] * scale, 1, market["tick_world_supply"], market["demand_capacity"]
        )
        rows[k] = {"gross": gross, "limit": gross / 1.25, "target_cost": gross / 1.4}
    return rows


def negotiate(costs, gross, qty, eta, remaining, alternative):
    """Private lot totals in USD. BATNA is next best net profit including holding cash."""
    required = {
        "extraction",
        "processing",
        "freight",
        "infrastructure",
        "maintenance",
        "fees",
        "losses",
        "holding",
        "purchase",
    }
    if (
        set(costs) != required
        or not all(positive(x) for x in (gross, qty, eta, remaining))
        or any(
            x is None or not math.isfinite(x) or x < 0
            for x in [*costs.values(), alternative]
        )
    ):
        return {"eligible": False, "reason": "incomplete economics"}
    total = math.fsum(costs.values())
    profit = gross - total
    floor = max(total * 1.25, total + alternative)
    return {
        "eligible": gross >= floor and profit > 0 and eta < remaining,
        "floor": floor,
        "target": max(total * 1.4, floor),
        "max_purchase": min(gross / 1.25, gross - alternative)
        - (total - costs["purchase"]),
        "batna": alternative,
        "extraction_per_t": costs["extraction"] / qty,
        "processing_per_t": costs["processing"] / qty,
        "delivered_per_t": total / qty,
        "profit": profit,
        "profit_per_t": profit / qty,
        "profit_per_tick": profit / eta,
        "payback_ticks": eta if profit >= 0 else None,
        "roi": profit / total if total else None,
    }


def process(recipes, market):
    """One batch, one node. Partial bids earn no credit for residual material."""

    def value(side, node, goods):
        left = goods.copy()
        total = 0
        for o in sorted(
            market[side], key=lambda o: o["limit_price"], reverse=side == "bids"
        ):
            k = o["commodity"]
            if o["node_id"] == node and k in left:
                q = min(left[k], o["remaining_qty"])
                left[k] -= q
                total += q * o["limit_price"]
        return total * (1 - market["fee"] if side == "bids" else 1 + market["fee"]), {
            k: v for k, v in left.items() if v > 1e-9
        }

    rows = []
    for node in sorted({o["node_id"] for o in market["bids"] + market["asks"]}):
        for r in recipes:
            cost, missing = value("asks", node, r["inputs"])
            raw, _ = value("bids", node, r["inputs"])
            net, left = value("bids", node, r["outputs"])
            rows.append(
                {
                    "node": node,
                    "recipe": r["id"],
                    "input_cost": None if missing else cost,
                    "missing": missing,
                    "net_output_bids": net,
                    "raw_exit": raw,
                    "unsold": left,
                    "room_before_processing": None
                    if missing
                    else net / (1 - market["fee"]) * (0.8 - market["fee"]) - cost,
                }
            )
    return sorted(rows, key=lambda x: x["raw_exit"] - x["net_output_bids"])


def engineer(modules, mult, sites):
    lab.source("site")
    parts = {m["kind"]: m for m in modules}
    kit = [
        parts[k]
        for k in (
            "frame_static",
            "extractor",
            "solar_array",
            "battery_bank",
            "radiator",
            "sensor_suite",
        )
    ]

    def total(k):
        return sum(m[k] for m in kit)

    draw = parts["extractor"]["power_draw_kw"]

    def duty(flux, temp=290, fault=False):
        return lab.control(
            "site",
            {
                "solar_gen_kw": total("power_gen_kw") * flux,
                "nuclear_gen_kw": 0,
                "base_draw_kw": total("power_draw_kw") - draw,
                "full_duty_draw_kw": draw,
                "bus_temp_k": temp,
                "sel_latched": False,
                "has_active_fault": fault,
            },
        )["duty_cycle"]

    safe = not any([duty(1, 360), duty(1, 220), duty(1, 290, True), duty(0)])
    if (
        not safe
        or total("heat_gen_kw") > total("heat_reject_kw")
        or len(kit) - 1 > kit[0]["slot_capacity"]
    ):
        raise ValueError("unsafe site design")
    return {
        "hardware": total("import_cost") * mult,
        "mass_t": total("mass_t"),
        "draw_kw": total("power_draw_kw"),
        "heat_margin_kw": total("heat_reject_kw") - total("heat_gen_kw"),
        "safe_shutdown": safe,
        "driver_extra": parts["mass_driver"]["import_cost"] * mult,
        "nominal_t_per_tick": {
            s["id"]: duty(s["solar_flux"]) * total("extraction_rate_t") for s in sites
        },
    }


def historical(cache):
    """Pre-controller observations. No assumption of epoch continuity or live demand."""
    import json

    best = {}
    for name in (
        "book-3464.json",
        "bnl-ground-income/orderbook.json",
        "chip-orderbook.json",
        "freight-orderbook",
        "pharma-study-orderbook.json",
    ):
        path = cache / name
        if not path.is_file():
            continue
        book = json.loads(path.read_text())
        for o in book["orders"]:
            k = o["commodity"]
            if (
                o["side"] == "buy"
                and o["expires_tick"] > book["tick"]
                and o["limit_price"] > best.get(k, {}).get("bid", 0)
            ):
                best[k] = {"tick": book["tick"], "bid": o["limit_price"]}
    return best


def rank(lots, remaining):
    """Compare independent, fully costed lots to holding cash. Never aggregate bids."""
    ranked = []
    for lot in lots:
        quote = negotiate(
            lot["costs"],
            lot["gross"],
            lot["qty"],
            lot["eta"],
            min(remaining, lot.get("ticks", remaining)),
            lot["alternative"],
        )
        if quote["eligible"]:
            ranked.append({**lot, **quote})
    return sorted(
        ranked, key=lambda r: (r["profit"], r["profit_per_tick"]), reverse=True
    )


def licenses(levels, proposals):
    """Screen survey coverage. Neither matching data nor a proposal is a receipt."""
    matched = []
    unverified = []
    for c in proposals:
        terms = c["terms"]
        if terms["kind"] == "survey_data_transfer":
            ok = positive(levels.get(terms["node_id"])) and positive(c["payment"])
            (matched if ok else unverified).append(c["id"])
        elif terms["kind"] in {"software_license", "blueprint_license"}:
            # Mining has not registered or qualified any assets.
            unverified.append(c["id"])
    return {"matched": matched, "unverified": unverified}


def exit_screen(bid, fills, fee, tick, end):
    """Upper bounds only. Deduct non-market costs before quoting a supplier."""
    matches = [
        f
        for f in fills
        if f["buyer_id"] == bid["company_id"]
        and f["commodity"] == bid["commodity"]
        and f["node_id"] == bid["node_id"]
        and f["tick"] <= tick
    ]
    last = max(matches, key=lambda f: f["tick"], default={}).get("price")
    q = bid["remaining_qty"]
    gross = q * bid["limit_price"]
    room = gross * (1 / 1.25 - fee)
    return {
        "order": bid["id"],
        "gross": gross,
        "room": room,
        "ask_cap": room / q / (1 + fee),
        "target_cap": bid["limit_price"] * (1 / 1.4 - fee) / (1 + fee),
        "last_fill": last,
        "at_last_fill": q * last * (1 / 1.25 - fee) if last else None,
        "ticks": min(end, bid["expires_tick"]) - tick,
    }


def sourcing(market, item, destination, tonnes, customer):
    """Compare same-size buy limits at a uniform batch price. No assumed fills."""
    if not positive(tonnes):
        raise ValueError("positive tonnes required")

    def orders(side):
        return [
            o
            for o in market[side]
            if o["company_id"] != customer and o["commodity"] == item
        ]

    asks = orders("asks")
    bids = orders("bids")

    def depth(node):
        sellers = sorted(
            (o for o in asks if o["node_id"] == node), key=lambda o: o["limit_price"]
        )
        buyers = [o for o in bids if o["node_id"] == node]
        row = {
            "available": math.fsum(o["remaining_qty"] for o in sellers),
            "bid": max((o["limit_price"] for o in buyers), default=None),
            "bid_t": math.fsum(o["remaining_qty"] for o in buyers),
            "ask": sellers[0]["limit_price"] if sellers else None,
            "buy_limit_total": None,
            "expires": None,
        }
        filled = 0
        for o in sellers:
            filled += o["remaining_qty"]
            row["expires"] = min(row["expires"] or o["expires_tick"], o["expires_tick"])
            if filled >= tonnes:
                row["buy_limit_total"] = round(
                    tonnes * o["limit_price"] * (1 + market["fee"]), 6
                )
                break
        return row

    local = depth(destination)
    other = {}
    for node in sorted({o["node_id"] for o in asks + bids} - {destination}):
        row = depth(node)
        here, there = local["buy_limit_total"], row["buy_limit_total"]
        savings = None if here is None or there is None else round(here - there, 6)
        other[node] = dict(
            row,
            freight_ceiling=savings,
            freight_per_t=None if savings is None else savings / tonnes,
        )
    return {
        "item": item,
        "tonnes": tonnes,
        "destination": destination,
        "local": local,
        "other": other,
    }


def transport_review(check, nodes, freight, listings, epoch):
    """Advertised lift is not a delivery commitment. Preserve both endpoint hazards."""
    from .semiconductors import INTERNAL, US

    destination = check["destination"]
    qty = check["tonnes"]
    hazards = {n["id"]: n.get("collision_risk_pct") for n in nodes}
    available = None
    if (
        freight
        and freight.get("company") == US
        and freight.get("epoch") == epoch
        and freight.get("status") in {"read-only", "active"}
    ):
        available = freight.get("metrics", {}).get("available_t")
    review = {}
    for origin, row in check["other"].items():
        risk = [hazards.get(origin), hazards.get(destination)]
        reasons = ["unverified delivery"]
        if None in risk:
            reasons.append("unknown risk")
        if any(x is not None and x >= 100 for x in risk):
            reasons.append("collision")
        advertised = min(
            (
                l["unit_price"] * qty
                for l in listings
                if l["service_kind"] == "haulage"
                and l["company_id"] not in INTERNAL
                and l["node_id"] == origin
                and l.get("destination_node") == destination
                and positive(l["unit_price"])
                and positive(l["capacity"])
                and l["capacity"] >= qty
            ),
            default=None,
        )
        if advertised is None and (available is None or available < qty):
            reasons.append("capacity")
        room = row["freight_ceiling"]
        remaining = (
            room - advertised if room is not None and advertised is not None else None
        )
        if room is None:
            reasons.append("insufficient depth")
        elif room <= 0 or (remaining is not None and remaining <= 0):
            reasons.append("no savings")
        review[origin] = {
            "collision_pct": risk,
            "freight_t": available,
            "freight_tick": freight.get("tick") if available is not None else None,
            "expiry": min(
                (
                    t
                    for t in (row["expires"], check["local"]["expires"])
                    if t is not None
                ),
                default=None,
            ),
            "advertised_cost": advertised,
            "remaining_before_risk": remaining,
            "hold": reasons,
        }
    return review
