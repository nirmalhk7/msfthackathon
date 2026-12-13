"""Orbit-to-orbit transfer planner (free, local): pick tof_hours for launch_transit.

Follows /docs/physics section 3 exactly: node positions from catalog J2000 elements with
M(t) = M_0 + 2*pi * t_hours / T_hours, t_hours = tick * 8.64, rotated by (Omega, i, omega);
the server prices a transfer with a Lambert solve at (depart_sim_hours, tof_hours) and charges
ejection + capture burns. We assume both nodes share the Earth frame and the burns are
|v_lambert_1 - v_node_A| + |v_node_B - v_lambert_2| (not yet checked against a live transfer).

  python3 physics/transfer.py leo_equatorial geo_ring              # best tof over the next 4 ticks
  python3 physics/transfer.py leo_return geo_ring --ticks 8 --isp 450 --dry 9.2
"""
import argparse
import json
import math
import os
import urllib.request

MU_EARTH = 3.986004418e5        # km^3/s^2
G0 = 9.80665
CAT_URL = "https://space-race.durableintel.com/v1/catalog"


def catalog():
    with urllib.request.urlopen(CAT_URL, timeout=20) as r:
        return json.load(r)


def kepler_E(M, e):
    E = M if e < 0.8 else math.pi
    for _ in range(50):
        d = (E - e * math.sin(E) - M) / (1 - e * math.cos(E))
        E -= d
        if abs(d) < 1e-12:
            break
    return E


def rot(x, y, inc, raan, argp):
    """Perifocal (x, y, 0) -> inertial, classic 3-1-3 rotation."""
    cO, sO, ci, si, cw, sw = (math.cos(raan), math.sin(raan), math.cos(inc), math.sin(inc),
                              math.cos(argp), math.sin(argp))
    return ((cO * cw - sO * sw * ci) * x + (-cO * sw - sO * cw * ci) * y,
            (sO * cw + cO * sw * ci) * x + (-sO * sw + cO * cw * ci) * y,
            (sw * si) * x + (cw * si) * y)


def state(el, t_hours, mu=MU_EARTH):
    """Position (km) and velocity (km/s) of a node at t_hours from its catalog elements."""
    a, e = el["a"], el["e"]
    M = math.radians(el["mean_anomaly_0_deg"]) + 2 * math.pi * t_hours / el["period_hours"]
    E = kepler_E(math.fmod(M, 2 * math.pi), e)
    xp, yp = a * (math.cos(E) - e), a * math.sqrt(1 - e * e) * math.sin(E)
    n = math.sqrt(mu / a ** 3)
    edot = n / (1 - e * math.cos(E))
    vxp, vyp = -a * math.sin(E) * edot, a * math.sqrt(1 - e * e) * math.cos(E) * edot
    ang = (math.radians(el["inc_deg"]), math.radians(el["lon_asc_node_deg"]), math.radians(el["arg_periapsis_deg"]))
    return rot(xp, yp, *ang), rot(vxp, vyp, *ang)


def _stumpff(z):
    if z > 1e-6:
        s = math.sqrt(z)
        return (1 - math.cos(s)) / z, (s - math.sin(s)) / s ** 3
    if z < -1e-6:
        s = math.sqrt(-z)
        return (math.cosh(s) - 1) / -z, (math.sinh(s) - s) / s ** 3
    return 0.5, 1.0 / 6.0


def lambert(r1, r2, tof_s, mu=MU_EARTH, prograde=True):
    """Universal-variable Lambert (Curtis), single revolution. Returns (v1, v2) or None."""
    n1, n2 = math.sqrt(sum(c * c for c in r1)), math.sqrt(sum(c * c for c in r2))
    cr = (r1[1] * r2[2] - r1[2] * r2[1], r1[2] * r2[0] - r1[0] * r2[2], r1[0] * r2[1] - r1[1] * r2[0])
    cos_d = max(-1.0, min(1.0, sum(a * b for a, b in zip(r1, r2)) / (n1 * n2)))
    dth = math.acos(cos_d)
    if (cr[2] < 0) == prograde:
        dth = 2 * math.pi - dth
    A = math.sin(dth) * math.sqrt(n1 * n2 / (1 - math.cos(dth)))
    if abs(A) < 1e-9:
        return None

    def F(z):
        C, S = _stumpff(z)
        y = n1 + n2 + A * (z * S - 1) / math.sqrt(C)
        if y < 0:
            return None, None
        return (y / C) ** 1.5 * S + A * math.sqrt(y) - math.sqrt(mu) * tof_s, y

    lo, hi = -4 * math.pi ** 2, 4 * math.pi ** 2 - 1e-6
    while F(lo)[0] is None:
        lo += 0.1
        if lo >= hi:
            return None
    flo, fhi = F(lo)[0], F(hi)[0]
    if fhi is None or flo * fhi > 0:
        return None
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        fm, _y = F(mid)
        if fm is None:
            lo = mid
            continue
        if (fm < 0) == (flo < 0):
            lo, flo = mid, fm
        else:
            hi = mid
        if hi - lo < 1e-10:
            break
    z = 0.5 * (lo + hi)
    _f, y = F(z)
    f, g, gdot = 1 - y / n1, A * math.sqrt(y / mu), 1 - y / n2
    v1 = tuple((b - f * a) / g for a, b in zip(r1, r2))
    v2 = tuple((gdot * b - a) / g for a, b in zip(r1, r2))
    return v1, v2


def dv_for(el_a, el_b, depart_h, tof_h):
    r1, va = state(el_a, depart_h)
    r2, vb = state(el_b, depart_h + tof_h)
    best = None
    for pro in (True, False):
        sol = lambert(r1, r2, tof_h * 3600.0, prograde=pro)
        if not sol:
            continue
        v1, v2 = sol
        dep = math.sqrt(sum((x - y) ** 2 for x, y in zip(v1, va)))
        cap = math.sqrt(sum((x - y) ** 2 for x, y in zip(vb, v2)))
        if best is None or dep + cap < best[0]:
            best = (dep + cap, dep, cap)
    return best


def plan(src, dst, tick, ticks=4, tof_lo=2.0, tof_hi=30.0, step_h=0.05, cat=None):
    """Best (dv_km_s, depart_tick, tof_hours, dep, cap) for departures at tick .. tick+ticks-1."""
    cat = cat or catalog()
    nodes = {n["id"]: n for n in cat["nodes"]}
    ea, eb = nodes[src]["orbital_elements"], nodes[dst]["orbital_elements"]
    out = []
    for k in range(ticks):
        dep_h = (tick + k) * 8.64
        best = None
        tof = tof_lo
        while tof <= tof_hi:
            r = dv_for(ea, eb, dep_h, tof)
            if r and (best is None or r[0] < best[0]):
                best = (r[0], tick + k, round(tof, 2), r[1], r[2])
            tof += step_h
        if best:
            out.append(best)
    return sorted(out)


def hohmann_dv(a1, a2, di_deg):
    """Reference: two-burn Hohmann with the whole plane change at apoapsis (km/s)."""
    at = 0.5 * (a1 + a2)
    v1, vp = math.sqrt(MU_EARTH / a1), math.sqrt(MU_EARTH * (2 / a1 - 1 / at))
    va, v2 = math.sqrt(MU_EARTH * (2 / a2 - 1 / at)), math.sqrt(MU_EARTH / a2)
    di = math.radians(di_deg)
    return (vp - v1) + math.sqrt(va * va + v2 * v2 - 2 * va * v2 * math.cos(di)), math.pi * math.sqrt(at ** 3 / MU_EARTH) / 3600


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--ticks", type=int, default=4)
    ap.add_argument("--isp", type=float, default=450.0, help="vacuum Isp of the craft (thruster 450)")
    ap.add_argument("--dry", type=float, default=9.2, help="craft dry mass in t")
    a = ap.parse_args()
    cat = catalog()
    nodes = {n["id"]: n for n in cat["nodes"]}
    ea, eb = nodes[a.src]["orbital_elements"], nodes[a.dst]["orbital_elements"]
    href, tref = hohmann_dv(ea["a"], eb["a"], abs(ea["inc_deg"] - eb["inc_deg"]))
    print("tick %s | %s -> %s | Hohmann reference %.2f km/s, %.1f h" % (cat["tick"], a.src, a.dst, href, tref))
    for dv, k, tof, dep, cap in plan(a.src, a.dst, cat["tick"] + 1, a.ticks, cat=cat)[:5]:
        prop = a.dry * (math.exp(dv * 1000 / (a.isp * G0)) - 1)
        print("depart tick %d  tof_hours %.2f  dv %.2f km/s (eject %.2f + capture %.2f)  propellant %.1f t for %.1f t dry"
              % (k, tof, dv, dep, cap, prop, a.dry))


if __name__ == "__main__":
    main()
