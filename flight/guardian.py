# Site autonomy for anything we park in orbit (power satellite, spent upper stage):
# step_site(telem, mem) runs onboard once per tick. Keeps the craft powered and dodging.
# Rules from /docs/flight-vm + /docs/physics + live SKILL.md.
# VM rules: no try/lambda/class/with/is, no tuples; stateless (mem writes in helpers are lost).
# Every sensor is read through num(): a missing or None sensor must never raise or stop production.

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
    duty = 1.0          # always commanded: an omitted key may keep the last (throttled) value

    # coolant: run on whichever loop holds pressure; both weak -> dual. Missing sensor = -1.
    a = num(telem, "loop_a_kpa", -1.0)
    b = num(telem, "loop_b_kpa", -1.0)
    if a < 0.0 and b < 0.0:
        cmd["coolant_loop"] = "dual"        # no pressure sensors: bus temperature decides below
    elif a < 120.0 and b < 120.0:
        cmd["coolant_loop"] = "dual"
        duty = 0.0
    elif b > a:
        cmd["coolant_loop"] = "loop_b"
    else:
        cmd["coolant_loop"] = "loop_a"

    # Cryocooler stays OFF. v1 ran 120 kW and browned out our rocket; live docs: more than
    # ~9 kW on a spent stage (15 kW radiator) puts the bus above 395 K (-28% health/tick).
    cmd["cryocooler_kw"] = 0.0
    # Tanks over pressure: vent the residual propellant instead (docs). vent drains NODE
    # inventory first, so only when the node holds none of it (sensor present and zero).
    ull_keys = ["lox_ullage_kpa", "lh2_ullage_kpa", "lch4_ullage_kpa"]
    fuel_keys = ["fuel_lox_t", "fuel_lh2_t", "fuel_lch4_t"]
    inv_keys = ["inv_lox", "inv_lh2", "inv_lch4"]
    names = ["lox", "lh2", "lch4"]
    vent = {}
    for i in range(3):
        fuel = num(telem, fuel_keys[i], 0.0)
        if num(telem, ull_keys[i], 0.0) > ULLAGE_SOFT and fuel > 0.0 and num(telem, inv_keys[i], 1.0) <= 0.0:
            vent[names[i]] = fuel
    if len(vent) > 0:
        cmd["vent"] = vent

    gen = num(telem, "solar_gen_kw", 0.0) + num(telem, "nuclear_gen_kw", 0.0)
    full = max(num(telem, "base_draw_kw", 0.0), num(telem, "full_duty_draw_kw", 0.0))
    kwh = num(telem, "battery_kwh", 0.0)
    batt = num(telem, "battery_pct", -1.0)
    if batt < 0.0:      # no percentage: derive it, else trust last_power_ratio alone
        batt = 100.0
        cap = num(telem, "battery_cap_kwh", 0.0)
        if cap > 0.0:
            batt = 100.0 * kwh / cap
    ratio = num(telem, "last_power_ratio", 1.0)

    bus = num(telem, "bus_temp_k", 290.0)
    if bus > BUS_HOT:
        duty = min(duty, 0.3)

    # heater only from what this tick can pay for: surplus generation + 2% of the battery
    # per kW (a 40 kW heater would empty the spent stage's 60 kWh battery in one tick)
    heater = 0.0
    if bus < BUS_COLD and ratio >= 1.0:
        heater = min(40.0, (BUS_COLD + 4.0 - bus) * 3.0, max(0.0, gen - full) + 0.02 * kwh)
    cmd["heater_kw"] = heater

    # power budget: never let the bus brown out (unpowered = undodged debris). Shed the
    # payload only when it is the payload that is short of power (generation < full draw).
    if gen < full:
        if ratio < 1.0:
            duty = 0.0
        elif batt < 60.0:
            duty = min(duty, 0.5)
    eta = num(telem, "cme_eta_ticks", 99)
    if num(telem, "flare_active", False) or (eta > 0 and eta <= 2):
        duty = 0.0
    cmd["duty_cycle"] = duty
    if num(telem, "sel_latched", False):
        cmd["avionics_power_cycle"] = True
    if num(telem, "edac_seu_count", 0) > 0:
        cmd["edac_scrub"] = True
    # Always dodge: autonomy stand run auto2 took 6 strikes (-14% each) in 72 ticks with a
    # 50% risk threshold: passes come every 5 ticks whatever the risk reads, and
    # in_conjunction gave no warning. v2 evaded on ~48 of 72 ticks: no battery/heat/duty cost seen.
    cmd["evade_conjunction"] = True
    return cmd
