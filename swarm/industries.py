"""The ten industries BnL Corp. follows, and the public figures for each. Plain code, no AI.

Margins are sale price on Earth minus inputs at Earth prices. They leave out transport, power and plant, so they rank
industries; they do not prove a profit.
"""
import json
import pathlib

from . import engineering

HISTORY = pathlib.Path(__file__).with_name("history.json")
US = "co-36910"
INDUSTRIES = {
    "rockets": ("Rockets", "Launch vehicles and reusable boosters"),
    "satellites": ("Satellites", "Orbital power and computing"),
    "gas": ("Gas", "Propellant and xenon in space"),
    "pharma": ("Pharma", "Medicines made in zero gravity"),
    "ground_rental": ("Ground Rental", "Launch pads for other companies"),
    "telecom": ("Telecom", "Ground dishes and data relay"),
    "logistics": ("Space Logistics", "Freight to orbit"),
    "semiconductor": ("Semiconductor", "Chips made in zero gravity"),
    "refinery": ("Refinery", "Ore into refined metals"),
    "rare_earth": ("Rare Earth", "Asteroid mining"),
}


def usd(v):
    return f"-${-v:,.0f}" if v < 0 else f"${v + 1e-6:,.0f}" if v >= 10 else f"${v:,.2f}"


def share(v):
    return f"{v:.1%}" if 0 < v < 0.1 else f"{v:.0%}"


def margin(recipe, prices):
    """Value added by one batch."""
    cost = sum(t * prices[c] for c, t in recipe["inputs"].items())
    return sum(t * prices[c] for c, t in recipe["outputs"].items()) - cost


def our_power_income(bb):
    pulse = bb.store.latest("telemetry_pulse")
    v = pulse and pulse["data"].get("beamed_power_revenue_usd")
    return {"Our power income so far": usd(v)} if v else {}


def metrics(bb):
    """{industry: {label: value}} from the latest public snapshots. The first label is the headline figure."""
    snap = bb.snapshot("catalog")
    cat, macro = snap["data"], bb.snapshot("macro")["data"]["sectors"]
    prices, hubs = cat["spot_prices_earth"], cat["spot_prices_by_hub"]
    recipes = {r["id"]: r for r in cat["recipes"]}
    offers = bb.snapshot("listings")["data"]["listings"]
    board = [r["score"] for r in bb.snapshot("leaderboard")["data"]["leaderboard"]]
    orbits = engineering.orbits(cat)

    def selling(*kinds, words=(), without=()):
        found = [o for o in offers if o["service_kind"] in kinds
                 and (not words or any(w in o["description"].lower() for w in words))
                 and not any(w in o["description"].lower() for w in without)]
        return found

    def made(recipe, product):
        r = recipes[recipe]
        return {"Earth price": usd(prices[product]) + " per t",
                "Margin before transport": usd(margin(r, prices) / r["outputs"][product]) + " per t",
                "Needs": " + ".join(f"{t} t {c.replace('_', ' ')}" for c, t in r["inputs"].items())
                         + f" for {r['outputs'][product]} t", "Built in": r["required_module"].replace("_", " ")}

    def cheapest(found):
        return usd(min(o["unit_price"] for o in found)) if found else "none listed"

    pads = selling("launch_rideshare", words=("pad ", "pad,", "public", "/launch"), without=("dedicated", "kits at"))
    dishes = selling("launch_rideshare", "survey_intel", words=("dish", "relay", "bandwidth"))
    freight = selling("launch_rideshare", words=("dedicated", "rideshare to", "delivery"))
    rockets = selling("software_license")
    stock = selling("commodity_supply")
    mfg = macro["zero_g_manufacturing"]
    demand = {"Market filled": f"{share(mfg['saturation_ratio'])} of demand"}
    ours = lambda found: f"{sum(o['company_id'] == US for o in found)} of {len(found)}"  # noqa: E731
    flown = sum(bool(s.get("earth_orbit_achieved")) for s in board)
    worst, best = max(o["debris_t"] for o in orbits), min(o["debris_t"] for o in orbits)
    out = {
        "rockets": {"Companies that reached orbit": f"{flown} of {len(board)}",
                    "Boosters recovered": f"{sum(s.get('booster_recovered_count') or 0 for s in board):,.0f}",
                    "Flight programs for sale": f"{len(rockets)}, from {cheapest(rockets)}",
                    "Fuel on Earth": f"{usd(prices['lox'])} LOX, {usd(prices['lch4'])} methane per t"},
        "satellites": our_power_income(bb) | {"Power price": usd(macro["beamed_energy"]["clearing_price_usd"]) + " per MWh",
                       "Power market filled": f"{share(macro['beamed_energy']['saturation_ratio'])} of demand",
                       "Computing price": usd(macro["orbital_compute"]["clearing_price_usd"]) + " per PFLOP-tick",
                       "Computing market filled": f"{share(macro['orbital_compute']['saturation_ratio'])} of demand",
                       "Debris in low orbits": f"{best:,.1f} to {worst:,.1f} t"},
        "gas": {"LOX in low orbit": usd(hubs["leo_return"]["lox"]) + " per t",
                "LOX on Earth": usd(prices["lox"]) + " per t",
                "Hydrogen in low orbit": usd(hubs["leo_return"]["lh2"]) + " per t",
                "Xenon in low orbit": usd(hubs["leo_return"]["xenon"]) + " per t"},
        "pharma": made("zero_g_biopharma", "zero_g_biopharma") | demand,
        "ground_rental": {"Cheapest pad": cheapest(pads) + " per launch", "Pads on offer": str(len(pads)),
                          "Our offers": ours(pads)},
        "telecom": {"Our service income": usd(next((s.get("utility_revenue") or 0 for s in board
                                                    if s["name"] == "BnL Corp."), 0)),
                    "Dish and relay offers": str(len(dishes)), "Our offers": ours(dishes),
                    "Service income, all companies": usd(sum(s.get("utility_revenue") or 0 for s in board))},
        "logistics": {"Freight offers": str(len(freight)), "Our offers": ours(freight),
                      "Goods offered in orbit": str(len(stock)),
                      "Parts in GEO vs Earth": f"{usd(hubs['geo_ring']['structural_parts'])} vs "
                                               f"{usd(prices['structural_parts'])} per t"},
        "semiconductor": made("fabricate_zero_g_semiconductors", "zero_g_semiconductors") | demand,
        "refinery": made("refine_rare_earths", "refined_rare"),
        "rare_earth": {"Platinum metals": usd(prices["pgms"]) + " per t", "Raw ore": usd(prices["rare_earths"]) + " per t",
                       "Market filled": f"{share(macro['rare_metals']['saturation_ratio'])} of demand",
                       "Known asteroids": str(sum(a.startswith(("nea_", "belt_", "trojan_")) for a in cat["asteroids"]))},
    }
    return {"tick": snap["tick"], "industries": out}


# One trend per chart: {name: (industry or None for our own money, label, unit)}
TRENDS = {
    "power_income": (None, "Power income so far", "$"),
    "cash": (None, "Cash", "$"),
    "debt": (None, "Debt", "$"),
    "net_value": (None, "Net economic value", "$"),
    "power_price": ("satellites", "Power price per MWh", "$"),
    "compute_price": ("satellites", "Computing price per PFLOP-tick", "$"),
    "service_income": ("telecom", "Our service income so far", "$"),
    "in_orbit": ("rockets", "Companies that reached orbit", ""),
    "lox_orbit": ("gas", "LOX price in low orbit, per t", "$"),
    "pharma_price": ("pharma", "Zero-gravity medicine price, per t", "$"),
    "pad_price": ("ground_rental", "Cheapest launch pad, per launch", "$"),
    "freight_offers": ("logistics", "Freight offers on the market", ""),
    "chip_price": ("semiconductor", "Zero-gravity chip price, per t", "$"),
    "refined_price": ("refinery", "Refined rare metal price, per t", "$"),
    "platinum_price": ("rare_earth", "Platinum metals price, per t", "$"),
}


def trend_values(bb):
    """The current value of every trend we can read right now."""
    cat, macro = bb.snapshot("catalog")["data"], bb.snapshot("macro")["data"]["sectors"]
    earth, ten = cat["spot_prices_earth"], metrics(bb)["industries"]
    board = [r["score"] for r in bb.snapshot("leaderboard")["data"]["leaderboard"]]
    pulse = bb.store.latest("telemetry_pulse")
    ours = pulse["data"] if pulse else {}
    number = lambda s: float("".join(c for c in s.split(" ")[0] if c.isdigit() or c == ".") or "nan")  # noqa: E731
    pad = ten["ground_rental"]["Cheapest pad"]
    out = {
        "power_income": ours.get("beamed_power_revenue_usd"), "cash": ours.get("cash"), "debt": ours.get("credit_debt"),
        "net_value": next((s.get("net_economic_value") for s in board if s["name"] == "BnL Corp."), None),
        "power_price": macro["beamed_energy"]["clearing_price_usd"],
        "compute_price": macro["orbital_compute"]["clearing_price_usd"],
        "service_income": next((s.get("utility_revenue") for s in board if s["name"] == "BnL Corp."), None),
        "in_orbit": sum(bool(s.get("earth_orbit_achieved")) for s in board),
        "lox_orbit": cat["spot_prices_by_hub"]["leo_return"]["lox"], "pharma_price": earth["zero_g_biopharma"],
        "pad_price": number(pad) if pad[0] == "$" else None, "freight_offers": number(ten["logistics"]["Freight offers"]),
        "chip_price": earth["zero_g_semiconductors"], "refined_price": earth["refined_rare"], "platinum_price": earth["pgms"],
    }
    return {k: float(v) for k, v in out.items() if v is not None}


def record_trends(bb):
    """Add one point per trend. The first call loads the history saved with the code, so a new deployment has a past."""
    if not bb.one("SELECT 1 FROM sw_trends LIMIT 1") and HISTORY.exists():
        with bb.db:
            bb.db.executemany("INSERT OR IGNORE INTO sw_trends VALUES(?,?,?)",
                              [(k, t, v) for k, pts in json.loads(HISTORY.read_text()).items() for t, v in pts])
    tick = bb.snapshot("macro")["tick"]
    with bb.db:
        bb.db.executemany("INSERT OR REPLACE INTO sw_trends VALUES(?,?,?)",
                          [(k, tick, v) for k, v in trend_values(bb).items()])


LIVE = {"power_income": "beamed_power_revenue_usd", "cash": "cash", "debt": "credit_debt"}


def trend(bb, name, limit=160):
    rows = [(r["tick"], r["value"]) for r in bb.rows("SELECT tick,value FROM sw_trends WHERE name=? ORDER BY tick", name)]
    pulse = bb.store.latest("telemetry_pulse") if name in LIVE else None
    if pulse and pulse["data"].get(LIVE[name]) is not None and (not rows or pulse["tick"] > rows[-1][0]):
        rows.append((pulse["tick"], pulse["data"][LIVE[name]]))        # our own figures arrive every tick
    step = len(rows) // limit + 1
    return rows[::-1][::step][::-1]          # thin from the newest point, so the last value is always shown
