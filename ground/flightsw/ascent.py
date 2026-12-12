# Two-stage ascent: gravity turn, then altitude/vertical-speed guidance to a circular orbit.
import math


def step(telem, mem):
    reserve_t = 34.0
    alt = telem["alt_m"]
    r = telem["r_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    mu = telem["body_mu_m3_s2"]
    q = telem["dyn_pressure_pa"]
    mass = telem["mass_t"]
    thrust = telem["max_thrust_kn"]
    fuel = telem["stage_fuel_t"]
    body_r = telem["body_radius_m"]
    out = {"throttle": 1.0, "pitch_deg": 90.0, "stage_sep": False, "fairing_jettison": False}

    # Orbit from vis-viva.
    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    ecc = sqrt(max(0.0, 1.0 + 2.0 * energy * h * h / (mu * mu)))
    peri = -1.0e9
    if energy < 0.0:
        peri = (-mu / (2.0 * energy)) * (1.0 - ecc) - body_r

    if telem["stage_idx"] < 0.5:
        # Gravity turn: follow the air-relative velocity once the pitch kick has started it.
        wind = telem["wind_shear_ms"]
        fpa = degrees(atan2(vr, max(1.0, telem["v_rel_tangential_ms"] - wind)))
        if alt < 250.0 or vr < 45.0:
            pitch = 90.0
        elif vr < 130.0:
            pitch = 90.0 - 7.0 * (vr - 45.0) / 85.0
        else:
            plan = 90.0 - 62.0 * sqrt(clamp((alt - 900.0) / 62000.0, 0.0, 1.0))
            room = 2.5
            if q < 12000.0:
                room = 6.0
            if q < 3000.0:
                room = 25.0
            pitch = clamp(plan, fpa - room, fpa + room)
        out["pitch_deg"] = clamp(pitch, 5.0, 90.0)
        accel = thrust / mass
        throttle = min(1.0, 42.0 / accel)
        if q > 26000.0:
            throttle = min(throttle, clamp(1.0 - (q - 26000.0) / 14000.0, 0.45, 1.0))
        out["throttle"] = clamp(throttle, 0.32, 1.0)
        if fuel <= reserve_t:
            out["throttle"] = 0.0
            out["stage_sep"] = True
        return out

    if telem["fairing_attached"] and alt > 112000.0:
        out["fairing_jettison"] = True

    # Upper stage: reach target altitude with zero vertical speed at circular speed.
    goal = telem["target_alt_m"] - 20000.0
    v_goal = sqrt(mu / (body_r + goal))
    if peri >= 165000.0 and ecc < 0.05:
        out["throttle"] = 0.0
        return out
    accel = max(0.1, thrust / mass)
    need = max(1.0, v_goal - vt)
    ve = telem["isp_eff_s"] * 9.80665
    tgo = max(4.0, (ve / accel) * (1.0 - exp(-need / ve)))
    up = 6.0 * (goal - alt) / (tgo * tgo) - 4.0 * vr / tgo
    up = clamp(up, -12.0, 12.0) + mu / (r * r) - vt * vt / r
    if tgo < 12.0:
        up = clamp(-vr / 4.0, -3.0, 3.0) + mu / (r * r) - vt * vt / r
    pitch = degrees(asin(clamp(up / accel, -0.5, 0.75)))
    if q > 1500.0:
        fpa = degrees(atan2(vr, max(1.0, telem["v_rel_tangential_ms"])))
        pitch = clamp(pitch, fpa - 12.0, fpa + 12.0)
    out["pitch_deg"] = pitch
    if need < 120.0:
        out["throttle"] = clamp(need / 120.0, 0.32, 1.0)
    return out
