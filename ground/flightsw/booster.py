# Stage-1 recovery to the offshore corridor: coast, entry burn, then one braking burn to touchdown.


def step(telem, mem):
    alt = telem["alt_m"]
    vr = telem["v_radial_ms"]
    vh = telem["v_rel_tangential_ms"]
    speed = telem["v_surface_ms"]
    mass = telem["mass_t"]
    g = telem["local_g_ms2"]
    single = telem["single_engine_thrust_kn"]
    n = int(telem["engine_count"])
    q = telem["dyn_pressure_pa"]
    out = {"throttle": 0.0, "pitch_deg": 90.0}
    retro = degrees(atan2(-vr, -vh))
    if speed > 4.0:
        out["pitch_deg"] = retro
    if vr >= 0.0:
        return out

    # Entry burn: shed speed before the dense air so Q and g-load stay inside limits.
    if alt < 55000.0 and alt > 12000.0:
        cap = 950.0 + 0.012 * max(0.0, alt - 20000.0)
        if speed > cap + 60.0 or q > 52000.0:
            mem["entry"] = True
        if speed < cap - 60.0 and q < 45000.0:
            mem["entry"] = False
        if mem.get("entry", False):
            use = int(clamp(ceil(30.0 * mass / single), 1, n))
            out["active_engines"] = use
            out["throttle"] = 1.0
        return out

    # Landing burn: constant-deceleration profile ending at 1.5 m/s at the surface.
    v_end = 1.5
    need = max(0.0, (speed * speed - v_end * v_end) / (2.0 * max(1.0, alt - 2.0)))
    single_accel = single / mass
    limit = min(3.0 * single / mass, 40.0) - g
    if not mem.get("land", False):
        if alt < 4000.0 and need > 0.50 * limit:
            mem["land"] = True
        return out
    want = g + need
    if speed < 45.0:
        goal = max(v_end, sqrt(2.0 * 5.0 * max(0.0, alt - 4.0)))
        want = g + clamp((-vr - goal) * 1.6, -9.0, 20.0) + (5.0 if goal > v_end else 0.0)
    # One engine can still be too strong near empty, so allow a full cutoff.
    use = int(clamp(ceil(want / single_accel), 1, n))
    throttle = want / (use * single_accel)
    out["active_engines"] = use
    if throttle < 0.32:
        out["throttle"] = 0.0
        if want > 0.2 * single_accel:
            out["throttle"] = 0.32
    else:
        out["throttle"] = min(1.0, throttle)
    if speed < 12.0:
        out["pitch_deg"] = clamp(90.0 + 4.0 * vh, 60.0, 120.0)
    return out
