"""EXPERIMENTAL booster-landing sim, built from the docs only. No real run has checked it.

Uses the same step rules the ascent twin proved (mass and thrust held per 0.5 s step, drag inside
RK4), with the booster rules from /docs/physics: constant C_d 1.15,
A_ref = clamp(6.5 + 0.045 * stage-1 propellant, 7, 28) m2, no wind term; limits Q <= 72 kPa,
load <= 14.5 g; touchdown <= 3.5 m/s inside the pad circle (1.5 km) or 20..680 km downrange.
Unknown on the real server: when the booster program starts, its exact telemetry, and how
touchdown is detected. Treat every result here as a design aid, not a prediction.

  python3 physics/booster_sim.py <ascent with a stage-1 reserve> flight/booster_landing.py --sweep

The ascent program needs one change to leave fuel in stage 1: stage when
`telem["stage_fuel_t"] <= 35.0` instead of `<= 0.05`.
"""
import argparse
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exact_sim as E

Q_LIMIT, G_LIMIT, V_TOUCH = 72000.0, 14.5, 3.5
PAD_RADIUS, SHIP_MIN, SHIP_MAX = 1500.0, 20000.0, 680000.0
CD = 1.15


class Booster:
    def __init__(self, sep, atm_disp=1.0, thrust_disp=1.0, vehicle=E.STARTER):
        self.st = vehicle["stages"][0]
        self.a_ref = E.clamp(6.5 + 0.045 * self.st["prop"], 7.0, 28.0)
        self.r, self.th, self.vr, self.vt = sep["r"], sep["th"], sep["vr"], sep["vt"]
        self.fuel, self.v_rot, self.elev, self.t = sep["fuel_t"], sep["v_rot"], sep["elev"], sep["t"]
        self.atm_disp, self.thrust_disp = atm_disp, thrust_disp
        self.g_load, self.pitch, self.peak_q, self.peak_g = 0.0, 90.0, 0.0, 0.0
        self.fuel0 = self.fuel

    def atm(self, alt):
        h = max(0.0, alt) + max(0.0, self.elev)
        if h >= E.ATM_TOP:
            return 0.0, 0.0
        h_eff = (1.04 if h < 12000.0 else 0.90) * E.H_SCALE
        e = math.exp(-h / h_eff) * E.clamp((E.ATM_TOP - h) / 6000.0, 0.0, 1.0) * self.atm_disp
        return E.RHO0 * e, E.P0 * e

    def mass(self):
        return (self.st["dry"] + self.fuel) * 1000.0

    def engine(self, throttle, active):
        _, p = self.atm(self.r - E.R_EARTH)
        eta = max(0.20, 1.0 - E.clamp((p / 101325.0) * (0.045 + 0.0072 * self.st["eps"]), 0.0, 0.72))
        one = self.st["f_vac"] * 1000.0 * eta * self.thrust_disp
        if throttle < 0.01 or self.fuel <= 0.0:
            return 0.0, 0.0, one
        n = int(E.clamp(active if active is not None else self.st["n"], 1, self.st["n"]))
        f = n * one * E.clamp(throttle, 0.32, 1.0)
        return f, f / (E.isp_vac(self.st) * eta * E.G0), one

    def aero(self, r, vr, vt):
        rho, _ = self.atm(r - E.R_EARTH)
        vat = vt - self.v_rot * (r / E.R_EARTH)
        v = math.hypot(vr, vat)
        q = 0.5 * rho * v * v
        drag = q * CD * self.a_ref
        return q, drag, (-drag * vr / v if v > 1e-9 else 0.0), (-drag * vat / v if v > 1e-9 else 0.0), v, vat

    def telem(self):
        q, drag, _, _, v, vat = self.aero(self.r, self.vr, self.vt)
        _, _, one = self.engine(1.0, 1)
        return {"phase": "booster_landing", "body_id": "earth", "t": self.t, "alt_m": self.r - E.R_EARTH, "r_m": self.r,
                "body_radius_m": E.R_EARTH, "body_g_ms2": E.G0, "local_g_ms2": E.MU_EARTH / (self.r * self.r),
                "rot_vel_ms": self.v_rot, "downrange_m": self.th * E.R_EARTH, "pad_error_m": abs(self.th * E.R_EARTH),
                "v_radial_ms": self.vr, "v_tangential_ms": self.vt, "v_rel_tangential_ms": vat, "v_surface_ms": v,
                "v_air_ms": v, "speed_ms": v, "dyn_pressure_pa": q, "g_load": self.g_load, "mass_t": self.mass() / 1000.0,
                "stage_idx": 0, "stage_fuel_t": self.fuel, "engine_count": self.st["n"],
                "single_engine_thrust_kn": one / 1000.0, "max_thrust_kn": one * self.st["n"] / 1000.0, "min_throttle": 0.32,
                "max_touchdown_speed_ms": V_TOUCH, "nozzle_eps": self.st["eps"]}

    def run(self, step_fn, t_limit=1500.0):
        mem, t_end = {}, self.t + t_limit
        while self.t < t_end:
            cmd = step_fn(self.telem(), mem) or {}
            throttle = float(cmd.get("throttle", 0.0))
            pitch = E.clamp(float(cmd.get("pitch_deg", 90.0)), -180.0, 180.0)
            f, mdot, _ = self.engine(throttle, cmd.get("active_engines"))
            m0 = self.mass()
            q, drag, _, _, _, _ = self.aero(self.r, self.vr, self.vt)
            self.g_load = (f + drag) / (m0 * E.G0)
            self.peak_q, self.peak_g = max(self.peak_q, q), max(self.peak_g, self.g_load)
            if q > Q_LIMIT:
                return self.result("broke_up", "Q %.0f kPa over the 72 kPa limit" % (q / 1000.0))
            if self.g_load > G_LIMIT:
                return self.result("broke_up", "load %.1f g over the 14.5 g limit" % self.g_load)
            pr = math.radians(pitch)
            f_r, f_t = f * math.sin(pr), f * math.cos(pr)

            def deriv(y):
                r, _, vr, vt = y
                _, _, d_r, d_t, _, _ = self.aero(r, vr, vt)
                return (vr, vt / r - self.v_rot / E.R_EARTH,
                        (f_r + d_r) / m0 - E.MU_EARTH / (r * r) + vt * vt / r, (f_t + d_t) / m0 - vr * vt / r)

            y = (self.r, self.th, self.vr, self.vt)
            k1 = deriv(y)
            k2 = deriv(tuple(u + E.DT / 2 * k for u, k in zip(y, k1)))
            k3 = deriv(tuple(u + E.DT / 2 * k for u, k in zip(y, k2)))
            k4 = deriv(tuple(u + E.DT * k for u, k in zip(y, k3)))
            self.r, self.th, self.vr, self.vt = (u + E.DT / 6 * (b + 2 * c + 2 * d + e)
                                                 for u, b, c, d, e in zip(y, k1, k2, k3, k4))
            self.fuel = max(0.0, self.fuel - mdot * E.DT / 1000.0)
            self.t += E.DT
            if self.r <= E.R_EARTH:
                _, _, _, _, v, _ = self.aero(E.R_EARTH, self.vr, self.vt)
                rng = self.th * E.R_EARTH
                where = "pad" if abs(rng) <= PAD_RADIUS else "ship" if SHIP_MIN <= rng <= SHIP_MAX else None
                if v <= V_TOUCH and where:
                    return self.result("landed", "touchdown %.1f m/s on the %s, %.0f km downrange" % (v, where, rng / 1000.0), v)
                why = "touchdown %.0f m/s (limit 3.5)" % v if v > V_TOUCH else "%.0f km downrange is outside 20..680 km" % (rng / 1000.0)
                return self.result("crashed", why, v)
        return self.result("timeout", "still flying")

    def result(self, outcome, note, v=None):
        return dict(outcome=outcome, note=note, t=self.t, touchdown_ms=v, downrange_km=self.th * E.R_EARTH / 1000.0,
                    fuel_left_t=self.fuel, fuel_used_t=self.fuel0 - self.fuel, peak_q_kpa=self.peak_q / 1000.0, peak_g=self.peak_g)


def fly_both(ascent_src, booster_src, az, shear, disp=(1.0, 1.0, 0.0), **site):
    """Ascent in the exact twin, then the booster from its separation state. Returns both results."""
    up = E.fly(ascent_src, az, shear, disp=disp, **site)
    sep = up.get("booster_state")
    if sep is None or sep["fuel_t"] <= 0.1:
        return up, dict(outcome="no_attempt", note="stage 1 separated with %.2f t: the game needs more than 0.1 t"
                        % (sep["fuel_t"] if sep else 0.0))
    return up, Booster(sep, atm_disp=disp[0], thrust_disp=disp[1]).run(E.load_step(booster_src, "<booster>"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("ascent")
    ap.add_argument("booster")
    ap.add_argument("--az", type=float, default=-15.7)
    ap.add_argument("--shear", type=float, default=10.0)
    ap.add_argument("--payload", type=float, default=9.8)
    ap.add_argument("--sweep", action="store_true")
    a = ap.parse_args()
    asc, boo = open(a.ascent).read(), open(a.booster).read()
    for label, src in (("ascent", asc), ("booster", boo)):
        for p in E.lint(src):
            print("LINT %s: %s" % (label, p))
    if not a.sweep:
        up, down = fly_both(asc, boo, a.az, a.shear, payload_t=a.payload)
        print("ascent :", up["outcome"], "-", up["diagnostic"], "| stage 2 fuel left %.1f t" % up["propellant_remaining_t"])
        print("booster:", down["outcome"], "-", down["note"], {k: round(v, 1) for k, v in down.items() if isinstance(v, float)})
        return
    rng = random.Random(5)
    cases = [(1.0, 1.0, 0.0)] + [(x, y, w) for x in (0.985, 1.015) for y in (0.990, 1.010) for w in (-1.0, 1.0)] + [
        (rng.uniform(0.985, 1.015), rng.uniform(0.990, 1.010), rng.uniform(-1, 1)) for _ in range(11)]
    orbit = landed = n = 0
    worst = dict(v=0.0, q=0.0, g=0.0, s2=99.0, left=99.0)
    fails = {}
    for shear in (0.0, 20.0, 40.0):
        for d in cases:
            up, down = fly_both(asc, boo, a.az, shear, d, payload_t=a.payload)
            n += 1
            orbit += up["outcome"] == "success"
            if up["outcome"] == "success":
                worst["s2"] = min(worst["s2"], up["propellant_remaining_t"])
            if down["outcome"] == "landed":
                landed += 1
                worst["v"] = max(worst["v"], down["touchdown_ms"])
                worst["left"] = min(worst["left"], down["fuel_left_t"])
            else:
                fails[down["note"].split(" (")[0][:60]] = fails.get(down["note"].split(" (")[0][:60], 0) + 1
            if "peak_q_kpa" in down:
                worst["q"], worst["g"] = max(worst["q"], down["peak_q_kpa"]), max(worst["g"], down["peak_g"])
    print("payload %.1f t, %d cases: orbit %d/%d | booster landed %d/%d" % (a.payload, n, orbit, n, landed, n))
    print("  worst: stage 2 fuel left %.1f t | touchdown %.1f m/s (limit 3.5) | booster Q %.0f kPa (limit 72) | %.1f g (limit 14.5) | booster fuel left %.1f t"
          % (worst["s2"], worst["v"], worst["q"], worst["g"], worst["left"]))
    for k, v in fails.items():
        print("  failed %d: %s" % (v, k))
    sys.exit(0 if landed == n and orbit == n else 1)


if __name__ == "__main__":
    main()
