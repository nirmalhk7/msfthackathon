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


def atm_frac(alt):
    # air density and pressure as a share of sea level (game atmosphere, pad 65 m up)
    h = max(0.0, alt) + 65.0
    if h >= 110000.0:
        return 0.0
    hs = 7560.0
    if h < 12000.0:
        hs = 8736.0
    return exp(-h / hs) * clamp((110000.0 - h) / 6000.0, 0.0, 1.0)


# Checked after every stand-in below has been tried; a sensor still missing then has no safe
# substitute, and the program stops at T+0 with every missing name in the error.
REQUIRED = ["alt_m", "v_radial_ms", "v_tangential_ms", "stage_idx", "stage_fuel_t", "mass_t",
            "max_thrust_kn", "speed_ms"]
# Starter Lifter Mk-I constants used only when a sensor is missing.
ROT_DEF = -61.363760494577434  # m/s, ground rotation speed along azimuth -15.7 from SaxaVord
PAYLOAD_DEF = 9.8              # t, assumed payload when mass_t is missing
DRY_REST = 4.212               # t, dry mass outside the two stages and the fairing
DRY1 = 31.62721739130435
DRY2 = 9.988695652173911
FAIR_T = 1.6153846153846154
PROP1 = 410.0
PROP2 = 110.0
RATE1 = 2.290571           # t/s, stage-1 propellant flow at full throttle (thrust_disp 1.0)
RATE2 = 0.255008           # t/s, stage-2 propellant flow


def step(telem_in, mem):
    # Server v18.3 stopped sending body_mu_m3_s2 (test-stand run 5). Every sensor that can be
    # rebuilt from the others, from vehicle constants or from history kept in `mem` gets a
    # stand-in here. Nothing below changes a value the server did send.
    telem = {}
    for k in telem_in:
        telem[k] = telem_in[k]
    n = mem.get("n", 0)
    mem["n"] = n + 1
    if telem.get("body_mu_m3_s2", None) == None:
        telem["body_mu_m3_s2"] = 3.986004418e14
    if telem.get("body_radius_m", None) == None:
        telem["body_radius_m"] = 6371000.0
    mu = telem["body_mu_m3_s2"]
    rb = telem["body_radius_m"]

    # stage_idx: engine count or nozzle, else our own record of the stage_sep we commanded
    if telem.get("stage_idx", None) == None:
        st = mem.get("stage", 0)
        ec = telem.get("engine_count", None)
        ne = telem.get("nozzle_eps", None)
        if ec != None:
            st = 0
            if ec < 5:
                st = 1
        elif ne != None:
            st = 0
            if ne > 40.0:
                st = 1
        telem["stage_idx"] = st
    stage = telem["stage_idx"]
    if telem.get("fairing_attached", None) == None:
        telem["fairing_attached"] = mem.get("fair", True)

    # altitude / radius: from each other, escape speed or local gravity, else integrate v_radial
    alt = telem.get("alt_m", None)
    r = telem.get("r_m", None)
    vr = telem.get("v_radial_ms", None)
    if alt == None:
        if r == None:
            ve = telem.get("escape_vel_ms", None)
            lg = telem.get("local_g_ms2", None)
            if ve != None and ve > 0.0:
                r = 2.0 * mu / (ve * ve)
            elif lg != None and lg > 0.0:
                r = sqrt(mu / lg)
        if r != None:
            alt = r - rb
        elif vr != None:
            alt = mem.get("ai", 0.0) + 0.25 * (mem.get("vi", 0.0) + vr)
            mem["ai"] = alt
            mem["vi"] = vr
        if alt != None:
            telem["alt_m"] = alt
    if telem.get("r_m", None) == None and alt != None:
        if r == None:
            r = alt + rb
        telem["r_m"] = r

    # v_radial: altitude change per step, pushed half a step forward
    if vr == None and alt != None:
        d1 = (alt - mem.get("a1", alt)) / 0.5
        vr = d1 + 0.5 * (d1 - mem.get("d1", 0.0))
        mem["d1"] = d1
        telem["v_radial_ms"] = vr
    if alt != None:
        mem["a1"] = alt

    # v_tangential: from inertial speed (exact size; sign from an air-relative estimate),
    # else air-relative or surface speed plus ground rotation, else downrange change per step
    vt = telem.get("v_tangential_ms", None)
    rot = telem.get("rot_vel_ms", None)
    if rot == None:
        rot = ROT_DEF
    sp = telem.get("speed_ms", None)
    if sp == None:
        sp = telem.get("orbital_speed_ms", None)
    if vt == None and vr != None and r != None:
        est = None
        vrt = telem.get("v_rel_tangential_ms", None)
        vs = telem.get("v_surface_ms", None)
        dn = telem.get("downrange_m", None)
        if vrt != None:
            est = vrt + rot * r / rb
        elif vs != None:
            est = rot * r / rb + sqrt(max(0.0, vs * vs - vr * vr))
        elif dn != None:
            w1 = r * ((dn - mem.get("dn", dn)) / 0.5 + rot) / rb
            est = w1 + 0.5 * (w1 - mem.get("w1", w1))
            mem["w1"] = w1
            mem["dn"] = dn
        if sp != None:
            if est == None:
                est = 2.0 * mem.get("t1", rot) - mem.get("t2", rot)
            vt = sqrt(max(0.0, sp * sp - vr * vr))
            if est < 0.0:
                vt = -vt
            mem["t2"] = mem.get("t1", rot)
            mem["t1"] = vt
        else:
            vt = est
        if vt != None:
            telem["v_tangential_ms"] = vt
    if telem.get("speed_ms", None) == None:
        if sp == None and vr != None and vt != None:
            sp = hypot(vr, vt)
        if sp != None:
            telem["speed_ms"] = sp

    # air speed and dynamic pressure
    if telem.get("v_air_ms", None) == None and vr != None and vt != None and r != None:
        vat = telem.get("v_rel_tangential_ms", None)
        if vat == None:
            vat = vt - rot * r / rb
        telem["v_air_ms"] = hypot(vr, vat)
    frac = None
    if telem.get("atm_pressure_pa", None) != None:
        frac = telem["atm_pressure_pa"] / 101325.0
    elif alt != None:
        frac = atm_frac(alt)
    if telem.get("dyn_pressure_pa", None) == None and frac != None and telem.get("v_air_ms", None) != None:
        telem["dyn_pressure_pa"] = 0.5 * 1.225 * frac * telem["v_air_ms"] * telem["v_air_ms"]

    # propellant: mass change since liftoff, else engine-out signs, else our own burn clock
    b1 = mem.get("b1", 0.0)
    b2 = mem.get("b2", 0.0)
    th = telem.get("max_thrust_kn", None)
    if th == None:
        se = telem.get("single_engine_thrust_kn", None)
        ec = telem.get("engine_count", None)
        if se != None and ec != None:
            th = se * ec
    fuel = telem.get("stage_fuel_t", None)
    mass = telem.get("mass_t", None)
    gl = telem.get("g_load", None)
    if mass != None and n == 0:
        mem["m0"] = mass
    if fuel == None:
        if stage != 0:
            fuel = max(0.0, PROP2 - RATE2 * b2)
        else:
            m0 = mem.get("m0", None)
            fuel = max(1.0, PROP1 - RATE1 * b1)
            if mass != None and m0 != None:
                fuel = PROP1 - (m0 - mass)
                if telem["fairing_attached"] == False:
                    fuel = fuel - FAIR_T
            elif th != None:
                if th <= 0.0:
                    fuel = 0.0
            elif gl != None and n > 20:
                if gl < 0.3:
                    fuel = 0.0
            else:
                # no engine-out sign at all: stage on the clock, late rather than early
                fuel = max(0.0, PROP1 - 0.99 * RATE1 * b1)
        telem["stage_fuel_t"] = fuel
    if th == None and frac != None:
        if stage == 0:
            th = 8010.0 * max(0.20, 1.0 - clamp(frac * 0.1602, 0.0, 0.72))
        else:
            th = 1160.0 * max(0.20, 1.0 - clamp(frac * 0.6066, 0.0, 0.72))
        if fuel <= 0.0:
            th = 0.0
    if th != None:
        telem["max_thrust_kn"] = th
    if mass == None and th != None:
        mass = DRY_REST + PAYLOAD_DEF + DRY2 + fuel
        if telem["fairing_attached"]:
            mass = mass + FAIR_T
        if stage == 0:
            mass = mass + DRY1 + PROP2
        elif gl != None and gl > 0.2 and th > 0.0 and mem.get("s2", 0) >= 2:
            mass = th / (gl * 9.80665)   # measured acceleration beats the assumed payload
        telem["mass_t"] = mass
    if stage != 0:
        mem["s2"] = mem.get("s2", 0) + 1

    missing = ""
    for k in REQUIRED:
        if telem.get(k, None) == None:
            missing = missing + " " + k
    if missing != "":
        return telem["MISSING SENSORS:" + missing]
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

    # history for the stand-ins above (top level of step: writes inside helpers are lost)
    burn = 0.5 * clamp(cmd["throttle"], 0.32, 1.0)
    if stage == 0 and cmd.get("stage_sep", False) == False:
        mem["b1"] = b1 + burn
    else:
        mem["b2"] = b2 + burn
        mem["stage"] = 1
    if cmd.get("fairing_jettison", False):
        mem["fair"] = False
    return cmd
