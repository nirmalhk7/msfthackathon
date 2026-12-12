# Starter Lifter Mk-I ascent program for the Space Race flight VM.
# Runs onboard every 0.5 s: step(telem, mem) -> {"throttle", "pitch_deg", "stage_sep", "fairing_jettison"}
# VM rules: no try/lambda/class/with/is, no tuples; only builtins listed in /docs/flight-vm.
# Stateless on purpose: test-stand run 1 showed writes to `mem` made inside helper
# functions are lost, which froze pitch at 88 deg. Every decision is recomputed each step.
# Stage 1: vertical rise, then an altitude-based pitch schedule, kept within the game's
#          aero-load limit (q * sin(aoa)) and throttled back near max-Q.
# Stage 2: closed-loop climb to TARGET_ALT while building orbital speed, then SECO (throttle 0).

KICK_SPEED = 55.0      # m/s air speed to start pitching over
PROG_ALT = 45000.0     # m, altitude where the stage-1 pitch schedule ends
PROG_PITCH = 25.0      # deg, pitch at the end of the schedule
PROG_EXP = 0.45        # shape of the schedule (lower = turns earlier)
AOA_LOAD = 0.20        # keep q*sin(aoa) under this share of max-Q (game RUD at 0.30)
Q_SOFT = 40000.0       # Pa, throttle back above this (RUD at 52-54 kPa)
TARGET_ALT = 165000.0  # m, altitude the closed loop flies to
VR_TAU = 55.0          # s, how fast to close altitude error
VR_MAX = 900.0         # m/s, cap on commanded climb or sink rate
CTRL_TAU = 18.0        # s, vertical-speed control time constant
PERI_CUT = 160000.0    # m, cut engines once periapsis reaches this
FAIRING_ALT = 115000.0 # m, jettison fairing above the atmosphere (top 110 km)


def orbit_of(telem):
    mu = telem["body_mu_m3_s2"]
    r = telem["r_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    en = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    e = sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (mu * mu)))
    if en >= 0.0:
        return [1e12, -1e12, e]
    a = -mu / (2.0 * en)
    rb = telem["body_radius_m"]
    return [a * (1.0 + e) - rb, a * (1.0 - e) - rb, e]


def air_fpa_deg(telem):
    # flight-path angle relative to the air, from the same v_air the game uses for aoa
    vr = telem["v_radial_ms"]
    v_air = telem.get("v_air_ms", None)
    if v_air == None:
        vat = telem.get("v_rel_tangential_ms", None)
        if vat == None:
            vat = telem["v_tangential_ms"] - telem.get("rot_vel_ms", 0.0) * telem["r_m"] / telem["body_radius_m"]
        v_air = hypot(vr, vat)
    if v_air < 15.0:
        return 90.0
    vat = sqrt(max(0.0, v_air * v_air - vr * vr))
    return degrees(atan2(vr, vat))


def aoa_limit_deg(telem, q):
    if q <= 5000.0:
        return 90.0
    lim = AOA_LOAD * telem.get("max_q_limit_pa", 52000.0) / q
    return degrees(asin(clamp(lim, 0.0, 1.0)))


def step(telem, mem):
    alt = telem["alt_m"]
    orb = orbit_of(telem)
    apo = orb[0]
    peri = orb[1]
    e = orb[2]
    cmd = {"throttle": 1.0}

    # SECO: valid orbit reached
    if peri >= PERI_CUT and e < 0.2 and apo < 3.5 * telem.get("target_alt_m", 220000.0):
        return {"throttle": 0.0, "pitch_deg": 0.0}

    # Staging: booster empty
    if telem["stage_idx"] == 0 and telem["stage_fuel_t"] <= 0.05:
        cmd["stage_sep"] = True
    if telem.get("fairing_attached", False) and alt > FAIRING_ALT:
        cmd["fairing_jettison"] = True

    v_air = telem.get("v_air_ms", telem["speed_ms"])
    fpa = air_fpa_deg(telem)
    q = telem.get("dyn_pressure_pa", 0.0)

    if telem["stage_idx"] == 0:
        # stage 1: altitude-based pitch schedule, kept close to the airflow
        if v_air < KICK_SPEED:
            pitch = 90.0
        else:
            frac = clamp(alt / PROG_ALT, 0.0, 1.0)
            pitch = 90.0 - (90.0 - PROG_PITCH) * pow(frac, PROG_EXP)
            lim = aoa_limit_deg(telem, q)
            pitch = clamp(pitch, fpa - lim, fpa + lim)
        if q > Q_SOFT:
            cmd["throttle"] = clamp(1.0 - (q - Q_SOFT) / 10000.0, 0.4, 1.0)
    else:
        # stage 2: fly to TARGET_ALT while building horizontal speed
        r = telem["r_m"]
        vt = telem["v_tangential_ms"]
        vr = telem["v_radial_ms"]
        g_eff = telem["body_mu_m3_s2"] / (r * r) - vt * vt / r
        a_f = telem["max_thrust_kn"] / max(1.0, telem["mass_t"])
        vr_des = clamp((TARGET_ALT - alt) / VR_TAU, -VR_MAX, VR_MAX)
        a_r = (vr_des - vr) / CTRL_TAU + g_eff
        if a_f <= 0.1:
            pitch = 0.0
        else:
            pitch = degrees(asin(clamp(a_r / a_f, -0.6, 0.97)))
        lim = aoa_limit_deg(telem, q)
        pitch = clamp(pitch, fpa - lim, fpa + lim)

    cmd["pitch_deg"] = clamp(pitch, -90.0, 90.0)
    return cmd
