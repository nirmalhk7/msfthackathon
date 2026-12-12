# Stage-1 booster landing for the Starter Lifter Mk-I (flight phase booster_landing).
# step(telem, mem) runs every 0.5 s after separation. Stateless: every decision is recomputed.
# EXPERIMENTAL: tuned only in physics/booster_sim.py, which is built from the docs and has never
# been checked against a real run. A failed landing costs nothing extra: the booster is
# otherwise thrown away.
# VM rules: no try/lambda/class/with/is, no tuples; throttle is 0 or 0.32..1.0.
# Pitch: +90 up, 0 forward along the ground track, 180 backward. Nothing defaults to retrograde.
#
# Three burns, all pointed against the surface-relative velocity:
#   1. braking burn in vacuum, only if the unpowered fall would overshoot the landing zone
#   2. entry burn if air pressure gets close to the 72 kPa limit
#   3. landing burn: follow a speed-versus-height line to 30 m, then sink at a constant 1.5 m/s

RANGE_MAX = 560000.0    # m, aim to come down short of this (drone-ship zone is 20..680 km)
LAND_RESERVE = 8.0      # t of fuel the braking and entry burns must leave for the landing
Q_ENTRY = 30000.0       # Pa, start the entry burn above this (limit 72,000)
DECEL = 7.0             # m/s2, planned slowing rate on the landing line
FINAL_ALT = 30.0        # m, below this hold V_FINAL instead of following the braking line
V_FINAL = 1.5           # m/s, planned touchdown speed (limit 3.5)
KP = 0.8                # 1/s, how hard to correct speed error on the landing line
G_CAP = 10.0            # g, keep thrust + drag under this (limit 14.5)


def get(telem, key, default):
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def step(telem, mem):
    alt = get(telem, "alt_m", 0.0)
    vr = get(telem, "v_radial_ms", 0.0)
    vh = get(telem, "v_rel_tangential_ms", 0.0)
    rng = get(telem, "downrange_m", 0.0)
    q = get(telem, "dyn_pressure_pa", 0.0)
    mass = max(1.0, get(telem, "mass_t", 36.0))
    fuel = get(telem, "stage_fuel_t", 0.0)
    one = max(1.0, get(telem, "single_engine_thrust_kn", 700.0))
    n_max = int(get(telem, "engine_count", 9))
    g = get(telem, "local_g_ms2", 9.81)
    speed = hypot(vr, vh)

    pitch = 90.0
    if speed > 1.0:
        pitch = degrees(atan2(0.0 - vr, 0.0 - vh))     # against the surface-relative velocity
    cmd = {"throttle": 0.0, "pitch_deg": pitch}
    if fuel <= 0.05:
        return cmd

    # 1. braking burn: where would it come down with no more thrust? (no-air estimate)
    if alt > 55000.0 and fuel > LAND_RESERVE:
        fall = (vr + sqrt(vr * vr + 2.0 * g * alt)) / g
        if rng + vh * fall > RANGE_MAX and vh > 50.0:
            cmd["throttle"] = 1.0
            cmd["active_engines"] = 3
            cmd["pitch_deg"] = 180.0                    # straight back along the ground track
            return cmd

    # 2. entry burn: hold air pressure down while there is fuel beyond the landing reserve
    if q > Q_ENTRY and fuel > LAND_RESERVE and vr < 0.0:
        drag_g = q * 1.15 * 24.95 / (mass * 1000.0) / 9.80665
        n = 3
        if drag_g + 3.0 * one / (mass * 9.80665) > G_CAP:
            n = 1                                       # air is already braking hard: add only a little
        if drag_g + one / (mass * 9.80665) <= G_CAP:
            cmd["throttle"] = 1.0
            cmd["active_engines"] = n
        return cmd

    # 3. landing burn: planned speed for this height, then the thrust that keeps us on that line
    if vr < 0.0 and alt < 12000.0:
        high = max(0.0, alt - FINAL_ALT)                # last FINAL_ALT metres: constant slow descent
        v_plan = V_FINAL + sqrt(2.0 * DECEL * high)
        if speed > v_plan - 5.0:
            drag_acc = q * 1.15 * 24.95 / (mass * 1000.0)
            slow = 0.0
            if high > 0.0:
                slow = DECEL
            want = g + slow + KP * (speed - v_plan) - drag_acc       # m/s2 of thrust along the path
            want = clamp(want, 0.0, max(0.0, G_CAP * 9.80665 - drag_acc))
            force = want * mass                                       # kN
            n = 1
            if force > one:
                n = 3
            if force > 3.0 * one:
                n = n_max
            throttle = force / (n * one)
            if throttle >= 0.2 or alt < 400.0:
                # near the ground never switch off: one engine at minimum still lets it sink gently
                cmd["throttle"] = clamp(throttle, 0.32, 1.0)
                cmd["active_engines"] = n
            if alt < 40.0 and speed < 6.0:
                cmd["pitch_deg"] = 90.0                 # last metres: straight up, no sideways push
    return cmd
