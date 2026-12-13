"""Local engineering estimates, never hosted qualification."""

import ast
import importlib
import math
import random
from pathlib import Path

PROGRAMS = {p: p for p in ("ascent", "atmospheric_reentry", "orbital_docking", "site")}
PROGRAMS.update(booster_landing="landing", powered_descent="landing")


def validate(code, entry):
    """Conservative straight-line subset for our bundled programs. Never eval input."""
    tree = ast.parse(code)
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if (
        len(functions) != 1
        or functions[0].name != entry
        or [a.arg for a in functions[0].args.args] != ["telem", "mem"]
    ):
        raise ValueError("entry point")
    nodes = list(ast.walk(tree))
    if len(code.encode()) > 24576 or len(nodes) > (
        2400 if entry == "step_site" else 4000
    ):
        raise ValueError("source budget")
    allowed = [
        "Module",
        "Import",
        "alias",
        "FunctionDef",
        "arguments",
        "arg",
        "Assign",
        "Return",
        "If",
        "IfExp",
        "Name",
        "Load",
        "Store",
        "Constant",
        "Subscript",
        "Dict",
        "BinOp",
        "UnaryOp",
        "BoolOp",
        "Compare",
        "Call",
        "Attribute",
        "Add",
        "Sub",
        "Mult",
        "Div",
        "Pow",
        "USub",
        "Not",
        "And",
        "Or",
        "Eq",
        "NotEq",
        "Lt",
        "LtE",
        "Gt",
        "GtE",
    ]
    for node in nodes:
        if type(node).__name__ not in allowed:
            raise ValueError(type(node).__name__)
        if isinstance(node, ast.alias) and (node.name != "math" or node.asname):
            raise ValueError("import")
        if isinstance(node, ast.Attribute) and ast.unparse(node) not in (
            "math.sqrt",
            "math.atan2",
            "math.degrees",
            "telem.get",
        ):
            raise ValueError("attribute")
        if isinstance(node, ast.Call) and ast.unparse(node.func) not in (
            "math.sqrt",
            "math.atan2",
            "math.degrees",
            "telem.get",
            "min",
            "max",
            "abs",
        ):
            raise ValueError("call")
        if isinstance(node, ast.Dict) and len(node.keys) > 256:
            raise ValueError("collection")
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Store)
            and ast.unparse(node.value) == "mem"
        ):
            raise ValueError("stateless programs only")


def source(phase):
    code = (Path(__file__).parent / "programs" / (PROGRAMS[phase] + ".py")).read_text()
    validate(code, "step_site" if phase == "site" else "step")
    return code


def control(phase, sensors):
    mod = importlib.import_module(".programs." + PROGRAMS[phase], __package__)
    if phase == "site":
        return mod.step_site(sensors, {})
    return mod.step(dict(sensors, phase=phase), {})


def zbo(boil, hot, leak_kw):
    return leak_kw / min(1.2, max(0.005, 0.28 * boil / max(15, hot - boil)))


def thermal(t, cmd, radiator_kw, mass_t, capacity_kj_k, sink_k):
    bus = t["bus_temp_k"]
    heat = (
        t["heat_gen_kw"] + cmd.get("heater_kw", 0) + 1.15 * cmd.get("cryocooler_kw", 0)
    )
    for _ in range(8):
        louver = max(0.045, min(1, (bus - 268) / 18))
        loss = radiator_kw * louver * (bus**4 - sink_k**4) / 9.19e9 + (
            0.011 + 0.00075 * mass_t
        ) * (bus - t["env_temp_k"])
        bus += (heat - loss) * 3888 / capacity_kj_k
    return bus


def rk4(state, mu, radius, rot, forces):
    def slope(x):
        r, _, vr, vt = x
        ar, at = forces(x)
        return vr, vt / r - rot / radius, ar - mu / r**2 + vt**2 / r, at - vr * vt / r

    def add(k, dt):
        return tuple(x + dt * y for x, y in zip(state, k))

    a = slope(state)
    b = slope(add(a, 0.25))
    c = slope(add(b, 0.25))
    d = slope(add(c, 0.5))
    return add([(i + 2 * j + 2 * k + l) / 6 for i, j, k, l in zip(a, b, c, d)], 0.5)


def ascent(
    stages,
    payload_t,
    rot,
    elevation,
    wind,
    seed=None,
    target=220000,
    diameter=4,
    length=12,
):
    """Earth chemical stages. Supplied fairing remains attached."""
    rng = random.Random(seed)
    density, thrust, bias = (
        (rng.uniform(0.985, 1.015), rng.uniform(0.99, 1.01), rng.uniform(-1, 1))
        if seed is not None
        else (1, 1, 0)
    )
    R, mu = 6371000, 3.986004418e14
    state = (R, 0, 0, rot)
    mass = payload_t + sum(s["dry_t"] + s["fuel_t"] for s in stages)
    area = math.pi * (max(1, diameter) / 2) ** 2
    base = max(0.14, min(0.34, 0.34 / math.sqrt(min(12, max(1.5, length / diameter)))))
    peak = 0

    def air(x):
        r, _, vr, vt = x
        h = max(0, r - R) + max(0, elevation)
        scale = (
            density
            * math.exp(-h / (8400 * (1.04 if h < 12000 else 0.9)))
            * min(1, max(0, (110000 - h) / 6000))
        )
        jet = math.exp(-0.5 * ((h - 11500) / 4200) ** 2)
        speed = (
            wind
            * (-1 if bias < -0.15 else 1)
            * (0.32 + 0.68 * jet)
            * min(1, max(0, (110000 - h) / 35000))
            * (1 + 0.1 * bias)
            if wind
            else bias * 26 * jet
        )
        rel = vt - rot * r / R - speed
        v = math.hypot(vr, rel)
        mach = v / math.sqrt(401.8 * max(190, 288 - 0.0055 * min(h, 12000)))
        q = 0.5 * 1.225 * scale * v * v
        cd = (
            base
            + 0.28 * math.exp(-(((mach - 1.05) / 0.32) ** 2))
            + (0.13 / math.sqrt(mach**2 - 0.85) if mach > 1.25 else 0)
        )
        return q, rel, v, q * area * cd / 1000, scale

    for stage in stages:
        fuel = stage["fuel_t"]
        eps = stage["eps"]
        isp = stage["isp_s"] * (0.91 + 0.13 * math.log(eps / 8) / math.log(15))
        for _ in range(6000):
            r, _, vr, vt = state
            q, rel, v, _, pressure = air(state)
            peak = max(peak, q)
            cmd = control(
                "ascent",
                {
                    "r_m": r,
                    "body_radius_m": R,
                    "body_mu_m3_s2": mu,
                    "v_radial_ms": vr,
                    "v_tangential_ms": vt,
                    "target_alt_m": target,
                    "alt_m": r - R,
                    "stage_fuel_t": fuel,
                    "dyn_pressure_pa": q,
                    "max_q_limit_pa": 52000,
                },
            )
            pitch = math.radians(cmd["pitch_deg"])
            aoa = min(math.pi, abs(pitch - math.atan2(vr, rel))) if v > 40 else 0
            force = stage["thrust_kn"] * thrust * cmd["throttle"]
            if (
                r < R
                or q > 52000
                or (q > 5000 and q * math.sin(aoa) > 15600)
                or force * (1 - min(0.72, pressure * (0.045 + 0.0072 * eps)))
                > 13 * mass * 9.80665
            ):
                return {"orbit": False, "peak_q": peak, "reason": "flight envelope"}
            if not force:
                return {"orbit": True, "peak_q": peak, "alt_m": r - R}
            if cmd["stage_sep"]:
                break
            used = min(fuel, 0.5 * force / (isp * 9.80665))
            force = used * 2 * isp * 9.80665

            def acceleration(x, force=force, eps=eps, pitch=pitch, mass=mass):
                _, horizontal, speed, drag, p = air(x)
                f = force * (1 - min(0.72, p * (0.045 + 0.0072 * eps)))
                drag /= max(0.001, speed)
                return (f * math.sin(pitch) - drag * x[2]) / mass, (
                    f * math.cos(pitch) - drag * horizontal
                ) / mass

            state = rk4(state, mu, R, rot, acceleration)
            mass -= used
            fuel -= used
        else:
            return {"orbit": False, "peak_q": peak, "reason": "timeout"}
        mass -= stage["dry_t"] + fuel
    return {"orbit": False, "peak_q": peak, "reason": "fuel exhausted"}


def pipeline(phase, name, assembly, blueprint=None):
    """Return independent stand, upload and binding requests for review."""
    code = source(phase)
    if phase == "site":
        return (
            {"code": code},
            {"kind": "upload_site_autonomy", "name": name, "source": code},
            {"kind": "bind_site_autonomy", "assembly_id": assembly, "program_id": name},
        )
    if not blueprint:
        raise ValueError("flight stand requires blueprint")
    return (
        {"blueprint_id": blueprint, "phase": phase, "script": code},
        {
            "kind": "upload_flight_software",
            "name": name,
            "phase": phase,
            "source": code,
        },
        {
            "kind": "bind_flight_software",
            "assembly_id": assembly,
            "phase": phase,
            "program_id": name,
        },
    )


def sweep(seeds, stages, payload_t, rot, elevation, wind, **options):
    source("ascent")
    return {
        seed: ascent(stages, payload_t, rot, elevation, wind, seed=seed, **options)
        for seed in seeds
    }
