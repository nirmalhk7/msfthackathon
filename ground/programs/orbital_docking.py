def step(telem, mem):
    n = telem["mean_motion_rad_s"]
    vx = telem["rel_vx_ms"]
    vy = telem["rel_vy_ms"]
    x = telem["rel_x_m"]
    y = telem["rel_y_m"]
    limit = max(0.001, telem["max_rcs_accel_ms2"])
    ax = -3 * n * n * x - 2 * n * vy - 0.04 * x - 0.4 * vx
    ay = 2 * n * vx + 0.4 * (min(1.5, -0.1 * y) - vy)
    return {
        "thrust_x": min(1, max(-1, ax / limit)),
        "thrust_y": min(1, max(-1, ay / limit)),
    }
