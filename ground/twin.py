"""Local RK4 flight twin built from /docs/physics sections 3 and 4 (ascent, booster_landing)."""
import math
import random
from dataclasses import dataclass, field

from .vm import Program

G0, DT = 9.80665, 0.5
R_E, MU_E, ATM_TOP = 6371000.0, 3.986004418e14, 110000.0
RHO0, P0, H_SCALE, T0, GAMMA_R, K_SG = 1.225, 101325.0, 8400.0, 288.0, 401.8, 1.7415e-4
PROPELLANT = {  # base vacuum Isp, tank fraction, LOX fraction, fuel commodity
    "kerolox": (342.0, 0.042, 0.720, "rp1"),
    "methalox": (378.0, 0.048, 0.780, "lch4"),
    "hydrolox": (455.0, 0.075, 0.857, "lh2"),
}


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


@dataclass
class Stage:
    propellant: str
    prop_t: float
    engines: int
    thrust_kn: float
    eps: float
    reusable: bool = False
    dry_t: float = 0.0

    def __post_init__(self):
        base, tank, _, _ = PROPELLANT[self.propellant]
        self.isp_vac = base * (0.91 + 0.13 * clamp(math.log(self.eps / 8) / math.log(15), 0, 1))
        if not self.dry_t:
            engines = max(self.engines * self.thrust_kn / 1150, 0.08 * self.engines)
            legs = min(4.5, 0.6 + 0.012 * self.prop_t) if self.reusable else 0.0
            self.dry_t = max(0.6, self.prop_t * tank + engines + 0.004 * (self.eps - 8) + legs + 0.45)


@dataclass
class Vehicle:
    stages: list
    fairing_d: float = 0.0
    fairing_l: float = 0.0
    fairing_t: float = 0.0
    max_q: float = 52000.0
    extra_dry_t: float = 0.0

    @classmethod
    def from_blueprint(cls, bp):
        f = bp["fairing"]
        stages = [Stage(s["propellant"], s["propellant_mass_t"], s["engine_count"], s["thrust_per_engine_kn"],
                        s["nozzle_expansion_ratio"], s["reusable"], s["dry_mass_t"]) for s in bp["stages"]]
        extra = bp["dry_mass_t"] - sum(s.dry_t for s in stages) - f["mass_t"]
        return cls(stages, f["diameter_m"], f["length_m"], f["mass_t"], f["max_q_pa"], max(0.0, extra))


# The team's starting vehicle, copied from the live blueprint bp_starter_lifter_mk1.
STARTER = Vehicle([Stage("methalox", 410, 9, 890, 16, True, 31.62721739130435),
                   Stage("hydrolox", 110, 2, 580, 78, False, 9.988695652173911)],
                  4.8, 12.5, 1.6153846153846154, 54000.0, 4.211999)


@dataclass
class Env:
    lat: float = 60.819
    azimuth: float = -15.7
    elevation: float = 65.0
    wind_ms: float = 0.0
    atm_disp: float = 1.0
    thrust_disp: float = 1.0
    wind_disp: float = 0.0

    @property
    def v_rot(self):
        return 465.1 * math.cos(math.radians(self.lat)) * math.sin(math.radians(self.azimuth))

    @classmethod
    def dispersed(cls, seed, **kw):
        rng = random.Random(seed)
        return cls(atm_disp=rng.uniform(.985, 1.015), thrust_disp=rng.uniform(.99, 1.01),
                   wind_disp=rng.uniform(-1, 1), **kw)

    def air(self, alt):
        h = max(0.0, alt) + max(0.0, self.elevation)
        if h >= ATM_TOP:
            return 0.0, 0.0, 300.0, 0.0
        scale = H_SCALE * (1.04 if h < 12000 else 0.90)
        decay = math.exp(-h / scale) * clamp((ATM_TOP - h) / 6000, 0, 1) * self.atm_disp
        sound = max(180.0, math.sqrt(GAMMA_R * max(190.0, T0 - 0.0055 * min(h, 12000))))
        bell = math.exp(-0.5 * ((h - 11500) / 4200) ** 2)
        if self.wind_ms:
            sign = -1 if self.wind_disp < -0.15 else 1
            wind = (sign * self.wind_ms * (0.32 + 0.68 * bell) * clamp((ATM_TOP - h) / 35000, 0, 1)
                    * (1 + 0.10 * self.wind_disp))
        else:
            wind = self.wind_disp * 26.0 * bell
        return RHO0 * decay, P0 * decay, sound, wind


def elements(r, vr, vt, mu=MU_E, body_r=R_E):
    """(periapsis_m, apoapsis_m, eccentricity) from vis-viva."""
    energy, h = 0.5 * (vr * vr + vt * vt) - mu / r, r * vt
    ecc = math.sqrt(max(0.0, 1 + 2 * energy * h * h / mu**2))
    if energy >= 0:
        return h * h / mu / (1 + ecc) - body_r, math.inf, ecc
    a = -mu / (2 * energy)
    return a * (1 - ecc) - body_r, a * (1 + ecc) - body_r, ecc


@dataclass
class Result:
    phase: str
    outcome: str
    t: float
    detail: dict = field(default_factory=dict)
    trace: list = field(default_factory=list)
    separation: dict = None

    @property
    def ok(self):
        return self.outcome == "success"


def _engine(stage, p_amb, env):
    loss = clamp(p_amb / 101325 * (0.045 + 0.0072 * stage.eps), 0, 0.72)
    eta = max(0.20, 1 - loss)
    return stage.thrust_kn * eta * env.thrust_disp, stage.isp_vac * eta


def _rk4(state, deriv):
    def shift(k, f):
        return [s + f * d for s, d in zip(state, k)]
    k1 = deriv(state)
    k2 = deriv(shift(k1, DT / 2))
    k3 = deriv(shift(k2, DT / 2))
    k4 = deriv(shift(k3, DT))
    return [s + DT / 6 * (a + 2 * b + 2 * c + d) for s, a, b, c, d in zip(state, k1, k2, k3, k4)]


def _throttle(cmd, count, fuel):
    raw = float(cmd.get("throttle", 0.0))
    if raw <= 0 or fuel <= 0:
        return 0.0, 0.0
    return clamp(raw, 0.32, 1.0), int(clamp(cmd.get("active_engines", count), 1, count)) / count


def _telem(phase, t, state, stage, idx, mass, fuel, env, aero, extra):
    r, theta, vr, vt = state
    rho, p_amb, sound, wind = env.air(r - R_E)
    single, isp = _engine(stage, p_amb, env)
    v_rel = vt - env.v_rot * r / R_E
    down = theta * R_E
    out = {
        "phase": phase, "body_id": "earth", "t": t, "alt_m": r - R_E, "r_m": r, "body_radius_m": R_E,
        "body_mu_m3_s2": MU_E, "body_g_ms2": G0, "gravity_ms2": G0, "local_g_ms2": MU_E / r**2,
        "rot_vel_ms": env.v_rot, "escape_vel_ms": math.sqrt(2 * MU_E / R_E), "target_alt_m": 220000.0,
        "downrange_m": down, "pad_error_m": abs(down), "v_radial_ms": vr, "v_tangential_ms": vt,
        "v_rel_tangential_ms": v_rel, "v_surface_ms": math.hypot(vr, v_rel), "wind_shear_ms": wind,
        "orbital_speed_ms": math.hypot(vr, vt), "mass_t": mass, "stage_idx": idx, "stage_fuel_t": fuel,
        "engine_count": stage.engines, "single_engine_thrust_kn": single, "min_throttle": 0.32,
        "max_thrust_kn": single * stage.engines, "isp_eff_s": isp, "nozzle_eps": stage.eps,
        "atm_pressure_pa": p_amb, "max_touchdown_speed_ms": 3.5,
    }
    out["speed_ms"] = out["orbital_speed_ms"] if phase == "ascent" else out["v_surface_ms"]
    out.update(aero)
    out.update(extra)
    return out


def fly_ascent(source, vehicle=STARTER, env=None, payload_t=0.0, fuel_fraction=1.0, max_t=1500, trace=False):
    """Fly one ascent. Succeeds only on an explicit throttle 0.0 inside the orbit envelope."""
    env, prog = env or Env(), Program(source)
    fuels = [s.prop_t * fuel_fraction for s in vehicle.stages]
    idx, fairing, limit = 0, True, vehicle.max_q
    area = math.pi * (max(1.0, vehicle.fairing_d) / 2) ** 2
    cd_base = clamp(0.34 / math.sqrt(clamp(vehicle.fairing_l / vehicle.fairing_d, 1.5, 12)), 0.14, 0.34)
    state, t, peak_q, peak_g, sep = [R_E, 0.0, 0.0, env.v_rot], 0.0, 0.0, 0.0, None
    trace_rows, lit = [], False

    def mass():
        return (sum(s.dry_t for s in vehicle.stages[idx:]) + sum(fuels[idx:]) + payload_t
                + vehicle.extra_dry_t + (vehicle.fairing_t if fairing else 0.0))

    def aero_at(s, pitch):
        r, _, vr, vt = s[:4]
        rho, _, sound, wind = env.air(r - R_E)
        vat = vt - env.v_rot * r / R_E - wind
        va = math.hypot(vr, vat)
        m = va / sound
        cd = cd_base + 0.28 * math.exp(-((m - 1.05) / 0.32) ** 2)
        if m > 1.25:
            cd += 0.13 / math.sqrt(max(0.3, m * m - 0.85))
        cd *= 1.0 if fairing else 2.75
        fpa = math.atan2(vr, vat) if va > 15 else math.pi / 2
        aoa = min(math.pi, abs(pitch - fpa)) if va > 40 else 0.0
        q = 0.5 * rho * va * va
        return vat, va, m, q, aoa, q * cd * area, K_SG * math.sqrt(rho / 1.5) * va**3

    pitch, g_load = math.pi / 2, 1.0

    def finish(outcome):
        peri, apo, ecc = elements(state[0], state[2], state[3])
        return Result("ascent", outcome, t, {
            "periapsis_km": peri / 1e3, "apoapsis_km": apo / 1e3, "ecc": ecc, "max_q_pa": peak_q,
            "peak_g": peak_g, "fuel_left_t": fuels[-1] if idx == len(fuels) - 1 else 0.0,
            "peak_ops": prog.peak_ops}, trace_rows, sep)

    while t < max_t:
        stage = vehicle.stages[idx]
        vat, va, mach, q, aoa, _, heat = aero_at(state, pitch)
        cmd = prog(_telem("ascent", t, state, stage, idx, mass(), fuels[idx], env, {
            "v_air_ms": va, "mach": mach, "dyn_pressure_pa": q, "aoa_deg": math.degrees(aoa),
            "heat_flux_wm2": heat, "g_load": g_load, "max_q_limit_pa": limit, "fairing_attached": fairing}, {})) or {}
        if cmd.get("fairing_jettison") and fairing:
            fairing = False
            if state[0] - R_E < ATM_TOP:
                limit = 14000.0
        if cmd.get("stage_sep") and idx + 1 < len(vehicle.stages):
            sep = {"state": list(state), "fuel_t": fuels[idx], "t": t}
            idx += 1
            stage = vehicle.stages[idx]
        pitch = math.radians(clamp(float(cmd.get("pitch_deg", 90)), -90, 90))
        throttle, share = _throttle(cmd, stage.engines, fuels[idx])
        peri, apo, ecc = elements(state[0], state[2], state[3])
        if lit and throttle < 0.01 and peri >= 145000 and ecc < 0.22 and apo < 4 * 220000:
            return finish("success")
        lit |= throttle > 0
        m0 = mass() * 1000
        _, p_amb, _, _ = env.air(state[0] - R_E)
        single, isp = _engine(stage, p_amb, env)
        force = single * 1000 * stage.engines * throttle * share
        flow = force / (isp * G0)

        def deriv(s):
            r, _, vr, vt = s[:4]
            m = m0 - s[4]
            vat, va, _, _, _, drag, _ = aero_at(s, pitch)
            dr, dt = (-drag * vr / va, -drag * vat / va) if va > 1e-6 else (0.0, 0.0)
            return [vr, vt / r - env.v_rot / R_E, (force * math.sin(pitch) + dr) / m - MU_E / r**2 + vt * vt / r,
                    (force * math.cos(pitch) + dt) / m - vr * vt / r, flow]

        stepped = _rk4([*state, 0.0], deriv)
        state = stepped[:4]
        fuels[idx] = max(0.0, fuels[idx] - stepped[4] / 1000)
        t += DT
        if state[0] < R_E:
            if t < 15 and state[2] <= 0:
                state = [R_E, 0.0, 0.0, env.v_rot]
            else:
                return finish("rud_ground_impact")
        _, va, _, q, aoa, drag, heat = aero_at(state, pitch)
        g_load = math.hypot(force, drag) / (mass() * 1000) / G0
        peak_q, peak_g = max(peak_q, q), max(peak_g, g_load)
        if trace:
            trace_rows.append((t, state[0] - R_E, state[2], state[3], math.degrees(pitch), throttle, q, mass()))
        if q > limit:
            return finish("rud_max_q")
        if q > 5000 and q * math.sin(aoa) > 0.30 * limit:
            return finish("rud_aoa")
        if not fairing and heat > 280000:
            return finish("rud_heating")
        if g_load > 13:
            return finish("rud_g_load")
    return finish("timeout")


def fly_booster(source, vehicle=STARTER, env=None, start=None, max_t=1200, trace=False):
    """Land stage 1. With no start state, use the published standalone test-stand state."""
    env, prog, stage = env or Env(), Program(source), vehicle.stages[0]
    if start:
        state, fuel = list(start["state"]), start["fuel_t"]
    else:
        state, fuel = [R_E + 62000, 95000 / R_E, 380.0, env.v_rot + 1550], stage.prop_t * 0.08
    area, t, peak_q, peak_g, g_load, rows = clamp(6.5 + 0.045 * stage.prop_t, 7, 28), 0.0, 0.0, 0.0, 0.0, []

    def aero_at(s):
        r, _, vr, vt = s[:4]
        rho, _, sound, _ = env.air(r - R_E)
        vat = vt - env.v_rot * r / R_E
        va = math.hypot(vr, vat)
        q = 0.5 * rho * va * va
        return vat, va, va / sound, q, q * 1.15 * area, K_SG * math.sqrt(rho / 2) * va**3

    def finish(outcome, speed):
        return Result("booster_landing", outcome, t, {
            "touchdown_ms": speed, "downrange_km": state[1] * R_E / 1e3, "fuel_left_t": fuel,
            "max_q_pa": peak_q, "peak_g": peak_g, "peak_ops": prog.peak_ops}, rows)

    while t < max_t:
        vat, va, mach, q, _, heat = aero_at(state)
        cmd = prog(_telem("booster_landing", t, state, stage, 0, stage.dry_t + fuel, fuel, env, {
            "v_air_ms": va, "mach": mach, "dyn_pressure_pa": q, "aoa_deg": 0.0, "heat_flux_wm2": heat,
            "g_load": g_load, "max_q_limit_pa": 72000.0, "fairing_attached": False}, {})) or {}
        pitch = math.radians(clamp(float(cmd.get("pitch_deg", 90)), -180, 180))
        throttle, share = _throttle(cmd, stage.engines, fuel)
        m0 = (stage.dry_t + fuel) * 1000
        single, isp = _engine(stage, env.air(state[0] - R_E)[1], env)
        force = single * 1000 * stage.engines * throttle * share
        flow = force / (isp * G0)

        def deriv(s):
            r, _, vr, vt = s[:4]
            m = m0 - s[4]
            vat, va, _, _, drag, _ = aero_at(s)
            dr, dt = (-drag * vr / va, -drag * vat / va) if va > 1e-6 else (0.0, 0.0)
            return [vr, vt / r - env.v_rot / R_E, (force * math.sin(pitch) + dr) / m - MU_E / r**2 + vt * vt / r,
                    (force * math.cos(pitch) + dt) / m - vr * vt / r, flow]

        before = state
        stepped = _rk4([*state, 0.0], deriv)
        state, fuel, t = stepped[:4], max(0.0, fuel - stepped[4] / 1000), t + DT
        _, va, _, q, drag, _ = aero_at(state)
        g_load = math.hypot(force, drag) / ((stage.dry_t + fuel) * 1000) / G0
        peak_q, peak_g = max(peak_q, q), max(peak_g, g_load)
        if trace:
            rows.append((t, state[0] - R_E, state[2], va, math.degrees(pitch), throttle, q, fuel))
        if state[0] <= R_E:
            speed = math.hypot(state[2], state[3] - env.v_rot)
            speed = max(speed, math.hypot(before[2], before[3] - env.v_rot * before[0] / R_E) if speed > 3.5 else 0)
            down = state[1] * R_E
            if speed > 3.5:
                return finish("rud_hard_landing", speed)
            if abs(down) <= 1500 or 20000 <= down <= 680000:
                return finish("success", speed)
            return finish("missed_recovery_zone", speed)
        if q > 72000:
            return finish("rud_max_q", va)
        if g_load > 14.5:
            return finish("rud_g_load", va)
    return finish("timeout", va)
