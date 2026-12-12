"""Orbital compute-station power and heat surrogate from /docs/physics section 5."""
import math

from .vm import Program

TICK_H, SUBSTEPS = 8.64, 8


def design(modules, catalog):
    specs = {m["kind"]: m for m in catalog["modules"]}
    parts = [specs[m] for m in modules]
    frame = parts[0]
    total = lambda key: sum(p[key] for p in parts)  # noqa: E731
    clusters = modules.count("compute_cluster")
    return {"mass_t": total("mass_t"), "cost": total("import_cost"), "slots_used": len(parts) - 1,
            "slots": frame["slot_capacity"], "solar_kw": total("power_gen_kw"), "draw_kw": total("power_draw_kw"),
            "base_kw": total("power_draw_kw") - 180.0 * clusters, "heat_kw": total("heat_gen_kw"),
            "compute_heat_kw": 176.0 * clusters, "reject_kw": total("heat_reject_kw"),
            "battery_kwh": total("storage_kwh"), "pflops": 4.5 * clusters}


def simulate(source, d, ticks=300, sunlit=0.94, sink_k=198.0, heat_capacity_kwh_k=None):
    """Return per-tick rows. Heat capacity is our assumption; the spec does not publish one."""
    prog = Program(source, "step_site")
    capacity = heat_capacity_kwh_k or d["mass_t"] * 0.25
    temp, battery, rows = 293.0, d["battery_kwh"], []
    for tick in range(ticks):
        gen = d["solar_kw"] * sunlit
        cmd = prog({"tick": tick, "bus_temp_k": temp, "battery_pct": battery / d["battery_kwh"] * 100,
                    "solar_gen_kw": gen, "nuclear_gen_kw": 0.0, "full_duty_draw_kw": d["draw_kw"],
                    "loop_a_kpa": 250.0, "loop_b_kpa": 250.0, "health": 1.0, "collision_risk_pct": 3.0})
        duty = cmd["duty_cycle"] if cmd["enabled"] else 0.0
        draw = d["base_kw"] + (d["draw_kw"] - d["base_kw"]) * duty + cmd["heater_kw"]
        available = gen + battery / TICK_H
        ratio = min(1.0, available / draw)
        battery = max(0.0, min(d["battery_kwh"], battery + (gen - draw) * TICK_H))
        heat = d["heat_kw"] - d["compute_heat_kw"] * (1 - duty * ratio) + cmd["heater_kw"]
        for _ in range(SUBSTEPS * 40):
            louver = max(0.045, min(1.0, (temp - 268) / 18))
            out = d["reject_kw"] * louver * (temp**4 - sink_k**4) / 9.190e9
            temp += (heat - out) * TICK_H / SUBSTEPS / 40 / capacity
        junction = 1.0 if 218 <= temp <= 335 else max(0.0, 1 - (temp - 335) / 50) if temp > 335 else 0.0
        rows.append({"tick": tick, "temp_k": temp, "duty": duty, "power_ratio": ratio,
                     "pflops": d["pflops"] * duty * ratio * junction, "battery_kwh": battery})
    return rows


def payback(cost, pflops, uptime, supply, capacity, ticks_left):
    """Own supply is priced into the published demand curve."""
    price = 620.0 / (1 + 0.65 * (supply + pflops * uptime) / capacity)
    per_tick = price * pflops * uptime
    return {"price": price, "per_tick": per_tick, "payback_ticks": math.ceil(cost / per_tick),
            "gross_over_horizon": per_tick * ticks_left}
