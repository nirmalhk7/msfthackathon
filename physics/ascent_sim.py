"""Local twin of the game's 0.5 s polar 2D RK4 ascent (from /docs/physics section 4).

Free to run. Use it to tune flight/ascent.py before paying for the test stand.
Usage: python3 physics/ascent_sim.py flight/ascent.py [--az 90] [--seeds 20]

Assumptions not spelled out in the docs (check against a real test-stand trace):
- pad tangential speed v_rot = 465.1 * cos(lat) * sin(az)
- control is sampled once per 0.5 s step and held through the RK4 sub-steps
- stage 2 ignites the step after stage_sep with no delay
"""
import argparse
import math
import random
import sys

G0 = 9.80665
R = 6371000.0
MU = G0 * R * R
ATM_TOP = 110000.0
RHO0, P0, H_SCALE, T0 = 1.225, 101325.0, 8400.0, 288.0
TARGET_ALT = 220000.0  # Earth parking_alt
MIN_PERI = ATM_TOP + 35000.0

# Starter Lifter Mk-I (bp_starter_lifter_mk1, from our telemetry snapshot)
STAGES = [
    dict(dry=31.62721739130435, prop=410.0, n=9, f_vac=890.0, eps=16.0, isp_base=378.0),
    dict(dry=9.988695652173911, prop=110.0, n=2, f_vac=580.0, eps=78.0, isp_base=455.0),
]
TOTAL_DRY = 47.443297658862875
FAIRING = dict(d=4.8, l=12.5, mass=1.6153846153846154, max_q=54000.0)
OTHER_DRY = TOTAL_DRY - STAGES[0]["dry"] - STAGES[1]["dry"] - FAIRING["mass"]


def isp_vac(st):
    eps_norm = min(1.0, max(0.0, math.log(st["eps"] / 8.0) / math.log(15.0)))
    return st["isp_base"] * (0.91 + 0.13 * eps_norm)


def atmosphere(alt, elev):
    h = max(0.0, alt) + max(0.0, elev)
    if h >= ATM_TOP:
        return 0.0, 0.0, 300.0, h
    h_eff = (1.04 if h < 12000.0 else 0.90) * H_SCALE
    tau = min(1.0, max(0.0, (ATM_TOP - h) / 6000.0))
    e = math.exp(-h / h_eff) * tau
    temp = max(190.0, T0 - 0.0055 * min(h, 12000.0))
    return RHO0 * e, P0 * e, max(180.0, math.sqrt(401.8 * temp)), h


def wind(h, shear, wind_disp):
    if shear == 0.0:
        return 0.0
    z = (h - 11500.0) / 4200.0
    sign = -1.0 if wind_disp < -0.15 else 1.0
    fade = min(1.0, max(0.0, (ATM_TOP - h) / 35000.0))
    return sign * shear * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade * (1.0 + 0.10 * wind_disp)


def orbit(r, vr, vt):
    en = 0.5 * (vr * vr + vt * vt) - MU / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (MU * MU)))
    if en >= 0:
        return float("inf"), -R, e
    a = -MU / (2.0 * en)
    return a * (1 + e) - R, a * (1 - e) - R, e


class Flight:
    def __init__(self, lat=60.819, az=90.0, elev=65.0, shear=7.42, seed=None):
        self.elev, self.shear = elev, shear
        rng = random.Random(seed)
        self.atm_disp = rng.uniform(0.985, 1.015) if seed is not None else 1.0
        self.thrust_disp = rng.uniform(0.990, 1.010) if seed is not None else 1.0
        self.wind_disp = rng.uniform(-1.0, 1.0) if seed is not None else 0.0
        self.v_rot = 465.1 * math.cos(math.radians(lat)) * math.sin(math.radians(az))
        self.r, self.th, self.vr, self.vt = R, 0.0, 0.0, self.v_rot
        self.stage = 0
        self.fuel = [s["prop"] for s in STAGES]
        self.fairing = True
        self.t = 0.0
        self.peak_q = 0.0
        self.peak_g = 0.0
        self.max_q_limit = FAIRING["max_q"]
        self.log = []
        self.trace = []

    def mass(self):
        m = OTHER_DRY + STAGES[1]["dry"] + self.fuel[1] + (FAIRING["mass"] if self.fairing else 0.0)
        if self.stage == 0:
            m += STAGES[0]["dry"] + self.fuel[0]
        return m * 1000.0

    def thrust(self, throttle, alt):
        st = STAGES[self.stage]
        if throttle < 0.01 or self.fuel[self.stage] <= 0:
            return 0.0, 0.0
        _, p, _, _ = atmosphere(alt, self.elev)
        loss = min(0.72, max(0.0, (p * self.atm_disp / 101325.0) * (0.045 + 0.0072 * st["eps"])))
        eta = max(0.20, 1.0 - loss)
        f = st["n"] * st["f_vac"] * 1000.0 * eta * self.thrust_disp * min(1.0, max(0.32, throttle))
        mdot = f / (isp_vac(st) * eta * G0)
        return f, mdot

    def aero(self, r, vr, vt, pitch):
        alt = r - R
        rho, _, a_snd, h = atmosphere(alt, self.elev)
        rho *= self.atm_disp
        vw = wind(h, self.shear, self.wind_disp)
        v_air_t = vt - self.v_rot * (r / R) - vw
        v_air = math.hypot(vr, v_air_t)
        mach = v_air / a_snd
        q = 0.5 * rho * v_air * v_air
        if self.fairing:
            a_ref = math.pi * (max(1.0, FAIRING["d"]) / 2.0) ** 2
            f_ratio = min(12.0, max(1.5, FAIRING["l"] / FAIRING["d"]))
        else:
            a_ref, f_ratio = 16.0, 2.8
        cd = min(0.34, max(0.14, 0.34 / math.sqrt(f_ratio)))
        cd += 0.28 * math.exp(-(((mach - 1.05) / 0.32) ** 2))
        if mach > 1.25:
            cd += 0.13 / math.sqrt(max(0.3, mach * mach - 0.85))
        cd *= 1.0 if self.fairing else 2.75
        drag = q * cd * a_ref
        dr = -drag * vr / v_air if v_air > 1e-6 else 0.0
        dt = -drag * v_air_t / v_air if v_air > 1e-6 else 0.0
        fpa = math.atan2(vr, v_air_t) if v_air > 15.0 else math.pi / 2
        aoa = min(math.pi, abs(math.radians(pitch) - fpa)) if v_air > 40.0 else 0.0
        return dr, dt, q, aoa, v_air, v_air_t, mach, rho

    def deriv(self, s, throttle, pitch):
        r, th, vr, vt, m = s
        f, mdot = self.thrust(throttle, r - R)
        dr_, dt_, *_ = self.aero(r, vr, vt, pitch)
        pr = math.radians(pitch)
        fr, ft = f * math.sin(pr), f * math.cos(pr)
        return (vr, vt / r - self.v_rot / R,
                (fr + dr_) / m - MU / (r * r) + vt * vt / r,
                (ft + dt_) / m - (vr * vt) / r, -mdot)

    def telem(self):
        alt = self.r - R
        dr_, dt_, q, aoa, v_air, v_air_t, mach, rho = self.aero(self.r, self.vr, self.vt, getattr(self, "last_pitch", 90.0))
        st = STAGES[self.stage]
        f_full, _ = self.thrust(1.0, alt) if self.fuel[self.stage] > 0 else (0.0, 0.0)
        _, p, _, _ = atmosphere(alt, self.elev)
        return {
            "phase": "ascent", "body_id": "earth", "t": self.t, "alt_m": alt, "r_m": self.r,
            "body_radius_m": R, "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0,
            "local_g_ms2": MU / (self.r * self.r), "rot_vel_ms": self.v_rot,
            "escape_vel_ms": math.sqrt(2 * MU / self.r), "target_alt_m": TARGET_ALT,
            "downrange_m": self.th * R, "v_radial_ms": self.vr, "v_tangential_ms": self.vt,
            "v_rel_tangential_ms": v_air_t, "v_surface_ms": math.hypot(self.vr, self.vt - self.v_rot * self.r / R),
            "v_air_ms": v_air, "wind_shear_ms": self.shear, "orbital_speed_ms": math.hypot(self.vr, self.vt),
            "speed_ms": math.hypot(self.vr, self.vt), "mach": mach, "dyn_pressure_pa": q,
            "max_q_limit_pa": self.max_q_limit, "aoa_deg": math.degrees(aoa), "atm_pressure_pa": p,
            "mass_t": self.mass() / 1000.0, "stage_idx": self.stage, "stage_fuel_t": self.fuel[self.stage],
            "engine_count": st["n"], "single_engine_thrust_kn": f_full / 1000.0 / st["n"],
            "min_throttle": 0.32, "max_thrust_kn": f_full / 1000.0, "isp_eff_s": isp_vac(st),
            "nozzle_eps": st["eps"], "fairing_attached": self.fairing, "g_load": self.peak_g,
        }

    def run(self, step_fn, t_max=2400.0, verbose=False):
        mem = {}
        while self.t < t_max:
            tel = self.telem()
            cmd = step_fn(tel, mem)
            throttle = float(cmd.get("throttle", 0.0))
            pitch = float(cmd.get("pitch_deg", 90.0))
            if not (throttle == 0.0 or 0.32 <= throttle <= 1.0) or not (-90.0 <= pitch <= 90.0):
                return self.result("bad_command", f"throttle={throttle} pitch={pitch}")
            self.last_pitch = pitch
            if cmd.get("fairing_jettison") and self.fairing:
                self.fairing = False
                if self.r - R + self.elev < ATM_TOP:
                    self.max_q_limit = 14000.0
            if cmd.get("stage_sep") and self.stage == 0:
                self.stage = 1
            apo, peri, e = orbit(self.r, self.vr, self.vt)
            if throttle < 0.01 and self.t > 5.0:
                if peri >= MIN_PERI and e < 0.22 and apo < 4 * TARGET_ALT:
                    return self.result("success", f"SECO apo {apo/1000:.1f} km peri {peri/1000:.1f} km e {e:.3f}")
            # limits
            _, _, q, aoa, *_ = self.aero(self.r, self.vr, self.vt, pitch)
            self.peak_q = max(self.peak_q, q)
            if q > self.max_q_limit:
                return self.result("rud", f"max-Q {q:.0f} Pa")
            if q > 5000.0 and q * math.sin(aoa) > 0.30 * self.max_q_limit:
                return self.result("rud", f"aero load q*sin(aoa)={q*math.sin(aoa):.0f} at aoa {math.degrees(aoa):.1f}")
            # RK4 with control held
            m0 = self.mass()
            s = (self.r, self.th, self.vr, self.vt, m0)
            dt = 0.5
            k1 = self.deriv(s, throttle, pitch)
            k2 = self.deriv(tuple(a + dt / 2 * b for a, b in zip(s, k1)), throttle, pitch)
            k3 = self.deriv(tuple(a + dt / 2 * b for a, b in zip(s, k2)), throttle, pitch)
            k4 = self.deriv(tuple(a + dt * b for a, b in zip(s, k3)), throttle, pitch)
            ns = tuple(a + dt / 6 * (b + 2 * c + 2 * d + e_) for a, b, c, d, e_ in zip(s, k1, k2, k3, k4))
            f, _ = self.thrust(throttle, self.r - R)
            g = f / m0 / G0
            self.peak_g = max(self.peak_g, g)
            if g > 13.0:
                return self.result("rud", f"axial load {g:.1f} g")
            self.r, self.th, self.vr, self.vt = ns[0], ns[1], ns[2], ns[3]
            self.fuel[self.stage] = max(0.0, self.fuel[self.stage] - (m0 - ns[4]) / 1000.0)
            self.t += dt
            if self.t % 15.0 == 0.0:  # same 15 s spacing as the test-stand telemetry
                self.trace.append({"t_s": self.t, "alt_m": self.r - R, "speed_ms": math.hypot(self.vr, self.vt),
                                   "mass_t": self.mass() / 1000.0})
            if verbose and int(self.t * 2) % 40 == 0:
                self.log.append((self.t, self.r - R, self.vr, self.vt, pitch, throttle, q, self.stage, self.fuel[:], apo, peri))
            if self.r < R and self.t > 2.0:
                return self.result("crash", f"impact at T+{self.t:.0f}s")
            if self.stage == 1 and self.fuel[1] <= 0 and self.vr < 0 and throttle >= 0.01:
                return self.result("fuel_out", f"S2 empty, apo {apo/1000:.0f} peri {peri/1000:.0f} km")
        return self.result("timeout", "")

    def result(self, outcome, note):
        apo, peri, e = orbit(self.r, self.vr, self.vt)
        return dict(outcome=outcome, note=note, t=self.t, apo_km=apo / 1000, peri_km=peri / 1000, e=e,
                    s2_fuel_t=self.fuel[1], peak_q=self.peak_q, peak_g=self.peak_g)


def simulate(script_path, azimuth_deg, wind_shear_ms, seed=None):
    """Checker contract (physics/check_sim.py): result dict + 15 s trace."""
    f = Flight(az=azimuth_deg, shear=wind_shear_ms, seed=seed)
    res = f.run(load_step(script_path))
    res["propellant_remaining_t"] = res["s2_fuel_t"]
    res["trace"] = f.trace
    return res


def load_step(path):
    ns = {"__builtins__": __builtins__}
    for name in ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot", "exp",
                 "log", "log10", "pow", "floor", "ceil", "radians", "degrees", "fabs", "isnan", "isinf"):
        ns[name] = getattr(math, name)
    ns["clamp"] = lambda x, lo, hi: max(lo, min(hi, x))
    exec(compile(open(path).read(), path, "exec"), ns)
    return ns["step"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("program")
    ap.add_argument("--az", type=float, default=90.0)
    ap.add_argument("--seeds", type=int, default=0)
    ap.add_argument("--shear", type=float, default=7.42)
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    step = load_step(a.program)
    fl = Flight(az=a.az, shear=a.shear)
    res = fl.run(step, verbose=a.verbose)
    print("nominal:", res)
    if a.verbose:
        for row in fl.log:
            t, alt, vr, vt, p, th, q, stg, fu, apo, peri = row
            print(f"T+{t:6.0f} alt {alt/1000:6.1f} km vr {vr:7.0f} vt {vt:7.0f} pitch {p:5.1f} thr {th:.2f} q {q:6.0f} st {stg} fuel {fu[0]:6.1f}/{fu[1]:6.1f} apo {apo/1000:7.0f} peri {peri/1000:7.0f}")
    ok = 0
    for s in range(a.seeds):
        r = Flight(az=a.az, shear=a.shear, seed=s).run(step)
        ok += r["outcome"] == "success"
        if r["outcome"] != "success":
            print(f"seed {s}: {r}")
    if a.seeds:
        print(f"{ok}/{a.seeds} dispersed runs reached orbit")
    sys.exit(0 if res["outcome"] == "success" else 1)
