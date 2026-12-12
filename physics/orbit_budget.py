"""What happens to a Starter Lifter parked in orbit, measured from our lost rocket (flt-38202).

This is NOT an exact twin like physics/exact_sim.py. The docs give the in-orbit equations
(/docs/physics section 5) but not our vehicle's parameters, and live telemetry shows only five
rounded numbers per tick. Everything below is measured from one real flight
(physics/fixtures/orbit_loss_flt38202.json), so treat it as an estimate with one data point.

  python3 physics/orbit_budget.py                 # print the measured facts
  python3 physics/orbit_budget.py --load-kw 40    # will this electrical load brown out the rocket?
"""
import argparse
import json
import os

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "orbit_loss_flt38202.json")
TICK_HOURS = 8.64
BATTERY_KWH = 60.0           # telemetry: battery_kwh at full
RUNAWAY_K = 395.0            # docs: thermal runaway, -28% health per tick
WRECK_HEALTH = 0.05          # docs: at or below this the assembly becomes a wreck


def measure():
    d = json.load(open(FIXTURE))
    rows = [r for r in d["telemetry"] if r["node"] != "earth_saxavord"]
    bound = d["site_program_bound_tick"]
    idle = [r for r in rows if r["tick"] < bound]          # in orbit, no site program
    ctrl = [r for r in rows if r["tick"] >= bound]         # guardian v1 bound, battery drained
    n = len(idle) - 1
    first, steady = ctrl[0]["power_ratio"], ctrl[1]["power_ratio"]
    # first tick had the 60 kWh battery to spend, later ticks only solar:
    #   first = (solar*h + battery) / (demand*h),  steady = solar / demand
    demand_kw = BATTERY_KWH / ((first - steady) * TICK_HOURS)
    hits = [e for e in d["events"] if "debris strike" in (e["message"] or "")]
    return dict(
        idle_ticks=n,
        health_loss_per_tick=(idle[0]["health"] - idle[-1]["health"]) / n,
        boiloff_t_per_tick=(idle[1]["fuel_t"] - idle[-1]["fuel_t"]) / (n - 1),
        bus_start_k=idle[0]["bus_temp_k"], bus_end_k=idle[-1]["bus_temp_k"],
        bus_rise_last10=(idle[-1]["bus_temp_k"] - idle[-11]["bus_temp_k"]) / 10.0,
        v1_demand_kw=demand_kw, solar_kw=steady * demand_kw,
        battery_one_tick_kw=BATTERY_KWH / TICK_HOURS,
        unpowered_ticks_before_first_hit=hits[0]["tick"] - bound if hits else None,
        hits=len(hits), health_loss_per_hit=0.15,
        destroyed_after_ticks=d["destroyed_tick"] - rows[0]["tick"],
        dodges_while_powered=sum("Conjunction avoided" in (e["message"] or "") for e in d["events"]),
    )


def power_check(load_kw, m):
    """Power ratio for a constant electrical load, from the measured solar supply and battery."""
    if load_kw <= m["solar_kw"]:
        return dict(first=1.0, steady=1.0, verdict="OK: load is within the ~%.1f kW solar supply" % m["solar_kw"])
    first = min(1.0, (m["solar_kw"] * TICK_HOURS + BATTERY_KWH) / (load_kw * TICK_HOURS))
    steady = m["solar_kw"] / load_kw
    ticks = BATTERY_KWH / ((load_kw - m["solar_kw"]) * TICK_HOURS)
    return dict(first=first, steady=steady, verdict="BROWNOUT: battery empty in %.2f ticks, then power_ratio %.2f. "
                "Unpowered rockets cannot dodge debris (ours took the first hit %s ticks after losing power)."
                % (ticks, steady, m["unpowered_ticks_before_first_hit"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--load-kw", type=float, help="total electrical load your site program commands")
    args = ap.parse_args()
    m = measure()
    print("Measured on flt-38202 (one flight, rounded telemetry):")
    print("  no site program, %d ticks: health -%.1f%% per tick -> wreck in ~%.0f ticks" % (
        m["idle_ticks"], m["health_loss_per_tick"] * 100, (1.0 - WRECK_HEALTH) / m["health_loss_per_tick"]))
    print("  bus temperature %.0f K -> %.0f K, still rising %.1f K/tick (runaway at %.0f K)" % (
        m["bus_start_k"], m["bus_end_k"], m["bus_rise_last10"], RUNAWAY_K))
    print("  boil-off %.3f t per tick" % m["boiloff_t_per_tick"])
    print("  solar supply ~%.1f kW; battery %.0f kWh = %.1f kW for a single tick" % (
        m["solar_kw"], BATTERY_KWH, m["battery_one_tick_kw"]))
    print("  guardian v1 drew ~%.0f kW -> power_ratio 0.05 -> %d debris hits (-%.0f%% health each); "
          "%d passes were dodged while powered" % (m["v1_demand_kw"], m["hits"], m["health_loss_per_hit"] * 100,
                                                    m["dodges_while_powered"]))
    print("  rocket destroyed %d ticks (%.0f s real time) after reaching orbit" % (
        m["destroyed_after_ticks"], m["destroyed_after_ticks"] * 2.5))
    if args.load_kw is not None:
        r = power_check(args.load_kw, m)
        print("Load %.1f kW: first tick power_ratio %.2f, steady %.2f. %s" % (args.load_kw, r["first"], r["steady"], r["verdict"]))


if __name__ == "__main__":
    main()
