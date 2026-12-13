import math


def step(telem, mem):
    r = telem["r_m"]
    radius = telem["body_radius_m"]
    mu = telem.get("body_mu_m3_s2", 0.0)
    cutoff = 145000
    if mu <= 0:
        mu = telem["body_g_ms2"] * radius * radius
        # Surface gravity is rounded. Leave room above the game's 145 km threshold.
        cutoff = 150000
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    target = telem["target_alt_m"]
    if energy < 0:
        a = -mu / (2 * energy)
        e = math.sqrt(max(0, 1 + 2 * energy * (r * vt) ** 2 / mu**2))
        if (
            a * (1 - e) - radius >= cutoff
            and e < 0.22
            and a * (1 + e) - radius < 4 * target
        ):
            return {"throttle": 0.0, "pitch_deg": 0.0}
    alt = telem["alt_m"]
    pitch = max(10, 90 - 80 * math.sqrt(max(0, alt - 1000) / 90000))
    if alt > 90000:
        desired = max(0, (target - alt) / 150)
        pitch = max(-45, min(50, 18 + (desired - vr) * 0.08))
    throttle = 1.0
    if telem["dyn_pressure_pa"] > 0.8 * telem["max_q_limit_pa"]:
        throttle = 0.55
    return {
        "throttle": throttle,
        "pitch_deg": pitch,
        "stage_sep": telem["stage_fuel_t"] < 0.1,
    }
