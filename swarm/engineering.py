"""Plain code for everything that must be right: limits, prices, simulations and pass/fail.

Agents choose what to try. They cannot change a number or a verdict produced here.
"""
import math
import random
import statistics
from pathlib import Path

from ground.config import ROOT
from physics import orbit_sim
from physics.exact_sim import fly, load_step

FLIGHT = Path(ROOT) / "flight"
ASCENT, CARETAKER = FLIGHT / "ascent.py", FLIGHT / "guardian_fdir.py"

# The only launcher we have flown. Prices are our own receipts at earth_saxavord, ticks 3393 and 3434.
LAUNCHER = {"blueprint": "bp_starter_lifter_mk1", "payload_t": 13.5, "cost": 185_153, "fuel": 93_688}
PORT_LAT, AZIMUTHS = 60.819, (-20.0, 95.0)
PART_COST_FACTOR, PRICE_BUFFER = 0.93, 1.05
PARTS = sorted(k for k in orbit_sim.MOD if k != "frame_orbital")   # what orbit_sim can model
MIN_FUEL_T, TRIALS, STRESS_DEBRIS_T = 3.0, 20, 10.0
WINDS = (0.0, 10.0, 20.0)


def azimuth(inc):
    """Launch direction that gets closest to this inclination inside our corridor."""
    best = None
    for tenth in range(int(AZIMUTHS[0] * 10), int(AZIMUTHS[1] * 10) + 1):
        az = tenth / 10
        got = math.degrees(math.acos(math.cos(math.radians(PORT_LAT)) * math.sin(math.radians(az))))
        if best is None or abs(got - inc) < best[1]:
            best = (az, abs(got - inc))
    return best


def orbits(catalog):
    """LEO-class orbits with the plane change the starter lifter would have to pay for."""
    out = []
    for n in catalog["nodes"]:
        el = n.get("orbital_elements") or {}
        if n["body_id"] != "earth" or not el.get("a") or el["a"] > 8000 or el.get("parent") != "earth":
            continue
        az, miss = azimuth(el["inc_deg"])
        dv = 2 * 7772.5 * math.sin(math.radians(miss) / 2)
        out.append({"node": n["id"], "name": n["name"], "debris_t": round(n["orbital_debris_t"], 2),
                    "collision_risk_pct": round(n["collision_risk_pct"], 1), "plane_change_ms": round(dv),
                    "launch_azimuth_deg": az, "inc_deg": el["inc_deg"],
                    "reachable_with_starter": dv < 1600})
    return sorted(out, key=lambda o: (not o["reachable_with_starter"], o["debris_t"]))


def find_orbit(catalog, node):
    return next((o for o in orbits(catalog) if o["node"] == node), None)


def price(modules):
    """(mass_t, all-in dollars) for satellite + launcher + fuel, with a buffer for price moves."""
    parts = ["frame_orbital", *modules]
    mass = sum(orbit_sim.MOD[m][5] for m in parts)
    sat = sum(orbit_sim.MOD[m][6] for m in parts) * PART_COST_FACTOR
    return round(mass, 2), round((sat + LAUNCHER["cost"] + LAUNCHER["fuel"]) * PRICE_BUFFER)


def check_design(node, modules, budget, catalog):
    """Reasons this design is not allowed; empty when it may be tested."""
    unknown = sorted(set(modules) - set(PARTS))
    if unknown:
        return [f"unknown or unmodelled parts {unknown}; use {PARTS}"]
    bad = []
    if not 1 <= len(modules) <= 8:
        bad.append(f"frame_orbital has 8 slots, design uses {len(modules)}")
    mass, cost = price(modules)
    if mass > LAUNCHER["payload_t"]:
        bad.append(f"mass {mass} t is over the {LAUNCHER['payload_t']} t payload limit")
    if cost > budget:
        bad.append(f"all-in cost ${cost:,} is over the goal budget ${budget:,.0f}")
    if not set(modules) & set(orbit_sim.INDUSTRIAL):
        bad.append("no earning part: needs a compute_cluster or solar_power_transmitter")
    orbit = find_orbit(catalog, node)
    if not orbit:
        bad.append(f"{node} is not an orbit this launcher model covers")
    elif not orbit["reachable_with_starter"]:
        bad.append(f"{node} needs a {orbit['plane_change_ms']} m/s plane change, too much for the starter lifter")
    return bad


def _ascent(orbit, mass):
    rng, source, left, fails = random.Random(7), ASCENT.read_text(), [], []
    for wind in WINDS:
        for _ in range(6):
            disp = (rng.uniform(.985, 1.015), rng.uniform(.99, 1.01), rng.uniform(-1, 1))
            r = fly(source, orbit["launch_azimuth_deg"], wind, disp=disp, target_inc=orbit["inc_deg"], payload_t=mass)
            if r["outcome"] == "success" and r["propellant_remaining_t"] > 0:
                left.append(r["propellant_remaining_t"])
            else:
                fails.append(r["diagnostic"][:160])
    return {"flights": len(left) + len(fails), "reached_orbit": len(left),
            "min_fuel_left_t": round(min(left), 1) if left else 0.0, "first_failure": fails[0] if fails else None}


def _survival(modules, node, debris, risk, ticks):
    craft = orbit_sim.craft("mods:" + ",".join(["frame_orbital", *modules]))
    step = load_step(CARETAKER.read_text().replace("def step_site(", "def step(", 1), str(CARETAKER))
    runs = [orbit_sim.Orbit(craft, node, step, 2, seed=s, collision_risk=risk, debris_t=debris, storms=True,
                            horizon=ticks).run(ticks) for s in range(TRIALS)]
    return {"survived": sum(r.dead is None for r in runs), "trials": TRIALS,
            "median_ticks_alive": statistics.median(r.dead if r.dead is not None else ticks for r in runs),
            "hottest_k": round(max(row["bus"] for r in runs for row in r.log)),
            "brownout_ticks_worst": max(r.brown_ticks for r in runs),
            "median_income_usd": round(statistics.median(r.revenue for r in runs))}


def evaluate(node, modules, cost, horizon, catalog, macro):
    """Run both simulators at live debris and live prices. `passed` is decided here, not by an agent."""
    orbit = find_orbit(catalog, node)
    mass, _ = price(modules)
    sectors = macro["sectors"]
    orbit_sim.PRICE_POWER = sectors["beamed_energy"]["clearing_price_usd"]
    orbit_sim.PRICE_COMPUTE = sectors["orbital_compute"]["clearing_price_usd"]
    up = _ascent(orbit, mass)
    now = _survival(modules, node, orbit["debris_t"], orbit["collision_risk_pct"], horizon)
    worse = _survival(modules, node, orbit["debris_t"] + STRESS_DEBRIS_T, 100.0, horizon)
    checks = {
        "every simulated launch reaches orbit": up["reached_orbit"] == up["flights"],
        f"at least {MIN_FUEL_T} t of fuel left": up["min_fuel_left_t"] >= MIN_FUEL_T,
        "survives the whole horizon in 95% of runs": now["survived"] >= 0.95 * now["trials"],
        "pays for itself at today's debris": now["median_income_usd"] > cost,
        f"still pays for itself with {STRESS_DEBRIS_T:.0f} t more debris": worse["median_income_usd"] > cost,
    }
    return {"passed": all(checks.values()), "checks": checks, "ascent": up, "orbit_today": now,
            "orbit_worse_debris": worse, "cost_usd": cost, "horizon_ticks": horizon,
            "profit_today_usd": now["median_income_usd"] - cost,
            "profit_worse_debris_usd": worse["median_income_usd"] - cost,
            "debris_t": orbit["debris_t"], "tick": catalog["tick"],
            "caveat": "Local estimates. Orbit model is fitted to two lost craft and assumes a powered craft dodges debris."}
