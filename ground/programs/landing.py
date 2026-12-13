import math


def step(telem, mem):
    down = max(0, -telem["v_radial_ms"])
    drift = telem["v_rel_tangential_ms"]
    g = telem["local_g_ms2"]
    accel = telem["max_thrust_kn"] / max(0.001, telem["mass_t"])
    stop = (down * down + drift * drift) / (2 * max(0.01, accel - g))
    alt = telem["alt_m"]
    pitch = math.degrees(math.atan2(max(1, down), -drift))
    throttle = 0.0
    if alt <= stop * 1.2 + down + 5:
        throttle = min(
            1,
            max(
                0.32,
                (g + (down * down + drift * drift) / max(1, 2 * alt))
                / max(0.01, accel),
            ),
        )
    cmd = {"pitch_deg": pitch, "throttle": throttle}
    if telem["phase"] == "powered_descent":
        cmd["anchor_grapple"] = alt < 40 and telem["body_g_ms2"] < 0.05
    return cmd
