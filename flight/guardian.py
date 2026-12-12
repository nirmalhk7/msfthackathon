# Site autonomy for our rocket parked in orbit: step_site(telem, mem) runs onboard once per tick.
# Keeps it healthy so it keeps counting as an off-Earth asset: coolant leaks, cryo ullage,
# latch-ups, radiation bit flips and debris conjunctions. Rules from /docs/flight-vm + /docs/physics.
# VM rules: no try/lambda/class/with/is, no tuples; stateless (mem writes in helpers are lost).

ULLAGE_SOFT = 240.0     # kPa; relief valves vent propellant above 285
BUS_HOT = 335.0         # K; nominal 238..345, thermal throttle above
BUS_COLD = 248.0        # K; freeze damage below 218


def num(telem, key, default):
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def step_site(telem, mem):
    cmd = {"enabled": True, "auto_repair": True}

    # coolant: run on whichever loop holds pressure; both weak -> dual
    a = num(telem, "loop_a_kpa", 0.0)
    b = num(telem, "loop_b_kpa", 0.0)
    if a < 120.0 and b < 120.0:
        cmd["coolant_loop"] = "dual"
    elif b > a:
        cmd["coolant_loop"] = "loop_b"
    else:
        cmd["coolant_loop"] = "loop_a"

    # cryo zero-boil-off, only from spare power: v1 ran 120 kW and drained the battery to 0
    # (power_ratio 0.05). Boiled-off propellant costs little; a brownout costs health.
    spare = num(telem, "solar_gen_kw", 0.0) + num(telem, "nuclear_gen_kw", 0.0) - num(telem, "base_draw_kw", 0.0)
    batt = num(telem, "battery_pct", 0.0)
    ull = max(num(telem, "lox_ullage_kpa", 0.0), num(telem, "lh2_ullage_kpa", 0.0),
              num(telem, "lch4_ullage_kpa", 0.0))
    cryo = 0.0
    if ull > ULLAGE_SOFT and batt > 40.0:
        cryo = min(120.0, max(0.0, spare * 0.6))
    bus = num(telem, "bus_temp_k", 290.0)
    if bus > BUS_HOT:
        cryo = 0.0          # cryocooler dumps 1.15x its draw into our own radiator
        cmd["duty_cycle"] = 0.3
    cmd["cryocooler_kw"] = cryo

    heater = 0.0
    if bus < BUS_COLD:
        heater = min(40.0, (BUS_COLD + 4.0 - bus) * 3.0)
    if batt < 15.0:
        heater = min(heater, max(0.0, spare * 0.5))
    cmd["heater_kw"] = heater

    if num(telem, "sel_latched", False):
        cmd["avionics_power_cycle"] = True
    if num(telem, "edac_seu_count", 0) > 0:
        cmd["edac_scrub"] = True
    if num(telem, "in_conjunction", False) or num(telem, "collision_risk_pct", 0.0) > 50.0:
        cmd["evade_conjunction"] = True
    return cmd
