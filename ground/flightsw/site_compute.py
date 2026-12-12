# Orbital compute station: thermal, power and fault supervision once per tick.


def step_site(telem, mem):
    temp = telem.get("bus_temp_k", 295.0)
    battery = telem.get("battery_pct", 100.0)
    if battery <= 1.0:
        battery = battery * 100.0
    out = {"enabled": True, "priority": 5, "auto_repair": True, "duty_cycle": 1.0, "heater_kw": 0.0,
           "cryocooler_kw": 0.0}

    # Compute is flat up to 335 K and derates above, so shed load early and evenly.
    duty = 1.0
    if temp > 326.0:
        duty = clamp(1.0 - (temp - 326.0) / 30.0, 0.15, 1.0)
    supply = telem.get("solar_gen_kw", 0.0) + telem.get("nuclear_gen_kw", 0.0)
    draw = telem.get("full_duty_draw_kw", 0.0)
    if battery < 35.0 and draw > 1.0:
        duty = min(duty, clamp(0.92 * supply / draw, 0.0, 1.0))
    if battery < 12.0:
        duty = min(duty, 0.1)

    # Use both loops when healthy; isolate a leaking one.
    loop_a = telem.get("loop_a_kpa", 250.0)
    loop_b = telem.get("loop_b_kpa", 250.0)
    loops = 3
    if loop_a < 150.0 and loop_b >= 150.0:
        loops = 2
    elif loop_b < 150.0 and loop_a >= 150.0:
        loops = 1
    if temp < 262.0:
        loops = 1 if loop_a >= loop_b else 2
    out["coolant_loop"] = loops
    if temp < 245.0 and battery > 15.0:
        out["heater_kw"] = clamp((245.0 - temp) * 2.0, 5.0, 40.0)

    # Radiation: scrub soft errors, power-cycle a latch-up, ride out flares at lower load.
    out["edac_scrub"] = telem.get("edac_seu_count", 0) > 0 or bool(telem.get("flare_active", False))
    if telem.get("sel_latched", False):
        out["avionics_power_cycle"] = True
    eta = telem.get("cme_eta_ticks", None)
    if telem.get("flare_active", False) or (eta != None and eta >= 0 and eta <= 1):
        duty = min(duty, 0.6)

    out["evade_conjunction"] = telem.get("collision_risk_pct", 0.0) > 1.0
    if telem.get("solar_dust_coat", 0.0) > 0.08:
        out["eds_dust_sweep_kw"] = 8.0
    if telem.get("has_active_fault", False):
        out["gimbal_dither"] = True
    if telem.get("health", 1.0) < 0.95 and battery > 30.0:
        out["repair_kw"] = 10.0
    out["duty_cycle"] = duty
    return out
