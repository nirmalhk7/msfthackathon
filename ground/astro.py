"""Ephemeris, launch azimuth and Lambert transfer search from /v1/catalog elements.

Internal frame is the usual J2000 (x, y, z). The catalog reports (x, z, -y), so use
to_catalog() when comparing with its state vectors.
"""
import math

AU_KM = 149597870.7
TICK_H = 8.64
MU = {"sun": 1.32712440018e11, "earth": 398600.4418, "moon": 4904.8695, "mars": 42828.37,
      "jupiter": 126686534.0}
# The Moon has no orbital node of its own; the EML halo nodes share its angular elements.
MOON = {"a": 384400.0, "e": 0.0, "inc_deg": 5.145, "lon_asc_node_deg": 125.08, "arg_periapsis_deg": 318.15,
        "mean_anomaly_0_deg": 135.27, "period_hours": 655.728, "parent": "earth"}


def sub(a, b):
    return [x - y for x, y in zip(a, b)]


def norm(a):
    return math.sqrt(sum(x * x for x in a))


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def to_catalog(v):
    return [v[0], v[2], -v[1]]


def kepler(mean, e):
    """Eccentric anomaly by Newton iteration."""
    mean = math.remainder(mean, 2 * math.pi)
    x = mean if e < 0.8 else math.copysign(math.pi, mean)
    for _ in range(50):
        step = (x - e * math.sin(x) - mean) / (1 - e * math.cos(x))
        x -= step
        if abs(step) < 1e-13:
            break
    return x


def state(el, t_hours):
    """Position (km) and velocity (km/s) relative to the parent body."""
    a = el["a"] * (AU_KM if el["parent"] == "sun" else 1.0)
    e, rate = el["e"], 2 * math.pi / el["period_hours"]
    ecc = kepler(math.radians(el["mean_anomaly_0_deg"]) + rate * t_hours, e)
    b = math.sqrt(1 - e * e)
    ed = rate / 3600 / (1 - e * math.cos(ecc))
    flat = ((a * (math.cos(ecc) - e), a * b * math.sin(ecc)),
            (-a * math.sin(ecc) * ed, a * b * math.cos(ecc) * ed))
    w, i, o = (math.radians(el[k]) for k in ("arg_periapsis_deg", "inc_deg", "lon_asc_node_deg"))
    cw, sw, ci, si, co, so = math.cos(w), math.sin(w), math.cos(i), math.sin(i), math.cos(o), math.sin(o)
    out = []
    for x, y in flat:
        u, v = cw * x - sw * y, sw * x + cw * y
        out.append([co * u - so * ci * v, so * u + co * ci * v, si * v])
    return out[0], out[1]


def azimuth_for(lat_deg, inc_deg, lo, hi):
    """Azimuth inside [lo, hi] whose inclination is closest to inc_deg: (azimuth, plane error)."""
    def miss(az):
        c = math.cos(math.radians(lat_deg)) * math.sin(math.radians(az))
        return abs(math.degrees(math.acos(max(-1.0, min(1.0, c)))) - inc_deg)
    steps = int(round((hi - lo) / 0.05))
    best = min((lo + (hi - lo) * k / steps for k in range(steps + 1)), key=miss)
    return best, miss(best)


def _stumpff(z):
    if z > 1e-6:
        s = math.sqrt(z)
        return (1 - math.cos(s)) / z, (s - math.sin(s)) / s**3
    if z < -1e-6:
        s = math.sqrt(-z)
        return (math.cosh(s) - 1) / -z, (math.sinh(s) - s) / s**3
    return 0.5 - z / 24, 1 / 6 - z / 120


def lambert(r1, r2, tof_s, mu, prograde=True):
    """Single-revolution universal-variable Lambert. Returns (v1, v2), or None without a solution."""
    n1, n2 = norm(r1), norm(r2)
    cosine = max(-1.0, min(1.0, dot(r1, r2) / (n1 * n2)))
    angle = math.acos(cosine)
    if (r1[0] * r2[1] - r1[1] * r2[0] >= 0) != prograde:
        angle = 2 * math.pi - angle
    if abs(math.sin(angle)) < 1e-9:
        return None
    big_a = math.sin(angle) * math.sqrt(n1 * n2 / (1 - cosine))

    def tof(z):
        c, s = _stumpff(z)
        y = n1 + n2 + big_a * (z * s - 1) / math.sqrt(c)
        if y <= 0:
            return None, y
        return ((y / c) ** 1.5 * s + big_a * math.sqrt(y)) / math.sqrt(mu), y

    lo, hi = -200.0, 4 * math.pi**2 - 1e-6
    for _ in range(200):
        mid = (lo + hi) / 2
        value, _ = tof(mid)
        if value is None or value < tof_s:
            lo = mid
        else:
            hi = mid
    value, y = tof((lo + hi) / 2)
    if value is None or abs(value - tof_s) > 1e-3 * tof_s:
        return None
    f, g, gd = 1 - y / n1, big_a * math.sqrt(y / mu), 1 - y / n2
    return ([(b - f * a) / g for a, b in zip(r1, r2)], [(gd * b - a) / g for a, b in zip(r1, r2)])


def transfer_dv(el1, el2, t_hours, tof_hours):
    """Estimated rendezvous cost (km/s) between two nodes sharing a parent."""
    if el1["parent"] != el2["parent"]:
        raise ValueError("nodes must share a parent body; chain legs otherwise")
    r1, v1 = state(el1, t_hours)
    r2, v2 = state(el2, t_hours + tof_hours)
    best = None
    for prograde in (True, False):
        sol = lambert(r1, r2, tof_hours * 3600, MU[el1["parent"]], prograde)
        if sol:
            dv = norm(sub(sol[0], v1)) + norm(sub(v2, sol[1]))
            best = dv if best is None else min(best, dv)
    return best


def search(el1, el2, tick, window_ticks=24, tofs=None):
    """Porkchop scan. Returns the ten cheapest (dv_kms, depart_tick, tof_hours)."""
    tofs = tofs or [1 + 0.25 * k for k in range(120)]
    found = []
    for k in range(window_ticks):
        for tof in tofs:
            dv = transfer_dv(el1, el2, (tick + k) * TICK_H, tof)
            if dv:
                found.append((dv, tick + k, tof))
    return sorted(found)[:10]


def hohmann_dv(a1, a2, plane_deg, mu=MU["earth"]):
    """Phase-free lower bound, with the plane change combined into the outer burn."""
    v1, v2 = math.sqrt(mu / a1), math.sqrt(mu / a2)
    at = (a1 + a2) / 2
    vp, va = math.sqrt(mu * (2 / a1 - 1 / at)), math.sqrt(mu * (2 / a2 - 1 / at))
    return abs(vp - v1) + math.sqrt(va**2 + v2**2 - 2 * va * v2 * math.cos(math.radians(plane_deg)))
