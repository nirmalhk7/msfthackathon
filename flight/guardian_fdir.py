# Caretaker with spacecraft-style fault protection (FDIR: detect, isolate, recover).
# step_site(telem, mem) runs onboard once per tick. Same job as flight/guardian.py, but built
# the way flight software is usually structured:
#   modes            NOMINAL -> DEGRADED -> SAFE, with a hold time before leaving SAFE
#   power-positive   never command more load than generation; check last tick's result; shed in
#                    priority order (repair, cryocooler, payload, heater)
#   persistence      a fault must last PERSIST ticks before the mode changes (no flip-flopping)
#   hysteresis       heater and thermal throttle switch on and off at different temperatures
#   thermal control  feed-forward from the radiator law (how much heat can be shed at the set
#                    point) plus a slow integral trim on the measured bus temperature
#   latched backup   once on the backup coolant loop, stay there
#   sensor checks    a missing, None or absurd reading falls back to a safe default
# VM rules kept: no try/lambda/class/with/is, no tuples, only math builtins; `mem` is written
# only inside step_site (writes made in helper functions are lost on the real VM).
# Cannot fix on board: debris shrapnel wear. That needs a repack from the ground
# (control/debris_guard.py). This program reports the wear trend in mem["wear"] for telemetry.

T_COLD_ON = 248.0      # K, heater on below this
T_COLD_OFF = 256.0     # K, heater off above this
T_SET = 322.0          # K, bus set point when the payload has to be throttled (derate starts at 335)
T_HOT = 335.0          # K, hard throttle above this whatever the model says
T_RED = 345.0          # K, bus limit: SAFE
LOOP_MIN = 120.0       # kPa, a coolant loop below this is treated as failed
REPAIR_KW = 15.0       # measured: auto_repair draws 15 kW
MARGIN = 0.90          # use at most 90% of generation
PERSIST = 2            # ticks a fault must last
SAFE_HOLD = 3          # clean ticks before leaving SAFE
LOOP_FULL = 240.0      # kPa, nominal coolant loop pressure
SCRUB_EVERY = 4        # ticks between scheduled memory scrubs


def num(telem, key, default, lo, hi):
    v = telem.get(key, default)
    if v == None:
        return default
    if v != v or v < lo or v > hi:
        return default
    return v


def flag(telem, key):
    v = telem.get(key, False)
    if v == True:
        return True
    return False


def step_site(telem, mem):
    # ---- sensors, with range checks
    bus = num(telem, "bus_temp_k", 290.0, 50.0, 2000.0)
    gen = num(telem, "solar_gen_kw", 0.0, 0.0, 1e6) + num(telem, "nuclear_gen_kw", 0.0, 0.0, 1e6)
    base = num(telem, "base_draw_kw", 0.0, 0.0, 1e6)
    full = max(base, num(telem, "full_duty_draw_kw", base, 0.0, 1e6))
    ratio = num(telem, "last_power_ratio", 1.0, 0.0, 1.0)
    batt = num(telem, "battery_pct", 100.0, 0.0, 100.0)
    loop_a = num(telem, "loop_a_kpa", -1.0, 0.0, 1e5)
    loop_b = num(telem, "loop_b_kpa", -1.0, 0.0, 1e5)
    health = num(telem, "health", 1.0, 0.0, 1.0)
    heat = num(telem, "heat_gen_kw", 0.0, 0.0, 1e6)
    cap = num(telem, "heat_reject_kw", 0.0, 0.0, 1e6)
    sink = num(telem, "env_temp_k", 255.0, 3.0, 400.0)
    seu = num(telem, "edac_seu_count", 0.0, 0.0, 1e6)
    eta = num(telem, "cme_eta_ticks", -1.0, 0.0, 1e6)
    storm = flag(telem, "flare_active") or (eta >= 0.0 and eta <= 2.0)
    latched = flag(telem, "sel_latched")

    # ---- memory (all writes happen here, in step_site)
    n = mem.get("n", 0) + 1
    mode = mem.get("mode", "NOMINAL")
    trim = mem.get("trim", 0.0)
    wear = 0.7 * mem.get("wear", 0.0) + 0.3 * max(0.0, mem.get("health", health) - health)
    loop = mem.get("loop", "loop_a")
    heating = mem.get("heating", False)
    shed = mem.get("shed", 0)
    brown = mem.get("brown", 0)
    hot = mem.get("hot", 0)
    clean = mem.get("clean", 0)

    # ---- coolant: latch onto a loop that holds pressure
    both_bad = False
    cool = 1.0                      # share of the radiator the selected loop can still carry
    if loop_a >= 0.0 or loop_b >= 0.0:
        cur = loop_a
        other = loop_b
        other_name = "loop_b"
        if loop == "loop_b":
            cur = loop_b
            other = loop_a
            other_name = "loop_a"
        if other > cur + 20.0:      # leave a leaking loop early; the 20 kPa gap stops flip-flopping
            loop = other_name
            cur = other
        if cur < LOOP_MIN:
            both_bad = True
        cool = clamp(cur / LOOP_FULL, 0.0, 1.0)

    # ---- fault detection with persistence
    if ratio < 0.99:
        brown = brown + 1
        shed = min(4, shed + 1)
    else:
        brown = 0
        if n % 6 == 0 and shed > 0:
            shed = shed - 1          # try to restore one load level every 6 clean ticks
    if bus >= T_RED:
        hot = hot + 1
    else:
        hot = 0
    red = both_bad or latched or brown >= PERSIST or hot >= PERSIST
    yellow = storm or shed > 0 or bus > T_HOT or loop != "loop_a" or seu > 4.0

    # ---- mode logic
    if red:
        mode = "SAFE"
        clean = 0
    elif mode == "SAFE":
        clean = clean + 1
        if clean >= SAFE_HOLD:
            mode = "DEGRADED"
    elif yellow:
        mode = "DEGRADED"
    else:
        mode = "NOMINAL"

    # ---- thermal control: feed-forward from the radiator law, plus integral trim
    duty = 1.0
    if heat > 0.0 and cap > 0.0:
        shed_kw = cap * cool * (pow(T_SET, 4.0) - pow(sink, 4.0)) / 9.190e9   # heat the radiator sheds at T_SET
        ff = shed_kw / heat
        if ff < 1.0 or trim < 0.0:
            trim = clamp(trim + 0.002 * (T_SET - bus), -0.5, 0.2)             # only integrates while limited
            duty = clamp(ff + trim, 0.0, 1.0)
    if bus > T_HOT:
        duty = min(duty, 0.3)
    if bus < T_COLD_ON:
        heating = True
    elif bus > T_COLD_OFF:
        heating = False

    # ---- power-positive budget, loads in priority order
    budget = MARGIN * gen - base
    payload = max(0.0, full - base)
    if storm:
        duty = min(duty, 0.5)
    if mode == "SAFE":
        duty = 0.0
    if shed >= 3:
        duty = 0.0
    elif shed == 2:
        duty = min(duty, 0.5)
    if payload > 0.0 and duty > 0.0:
        duty = min(duty, clamp(budget / payload, 0.0, 1.0))
    spare = budget - payload * duty
    heater = 0.0
    if heating:
        heater = clamp((T_COLD_OFF - bus) * 3.0, 0.0, 40.0)
        heater = min(heater, max(0.0, spare))
        if shed >= 4:
            heater = 0.0
    spare = spare - heater
    repair = False
    if mode == "NOMINAL" and shed == 0 and health < 0.98 and spare >= REPAIR_KW and batt > 50.0:
        repair = True

    # ---- remember
    mem["n"] = n
    mem["mode"] = mode
    mem["trim"] = trim
    mem["bus"] = bus
    mem["wear"] = wear
    mem["health"] = health
    mem["loop"] = loop
    mem["heating"] = heating
    mem["shed"] = shed
    mem["brown"] = brown
    mem["hot"] = hot
    mem["clean"] = clean

    # ---- commands
    cmd = {"enabled": True, "evade_conjunction": True, "cryocooler_kw": 0.0}
    cmd["duty_cycle"] = duty
    cmd["heater_kw"] = heater
    cmd["auto_repair"] = repair
    if both_bad:
        cmd["coolant_loop"] = "dual"
    else:
        cmd["coolant_loop"] = loop
    if latched:
        cmd["avionics_power_cycle"] = True
    if seu > 0.0 or n % SCRUB_EVERY == 0 or storm:
        cmd["edac_scrub"] = True
    return cmd
