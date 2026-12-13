"""Parent-relative, right-handed J2000 vectors in km and km/s."""

from math import (
    acos,
    asin,
    cos,
    cosh,
    degrees,
    dist,
    hypot,
    pi,
    radians,
    sin,
    sinh,
    sqrt,
    tau,
)


def azimuth(port, target):
    lat = cos(radians(port["lat_deg"]))
    low, high = port["min_azimuth_deg"], port["max_azimuth_deg"]
    root = degrees(asin(max(-1, min(1, cos(radians(target)) / max(lat, 1e-14)))))
    candidates = [low, high] + [
        a + shift
        for a in (root, 180 - root, 90, -90)
        for shift in (-360, 0, 360)
        if low <= a + shift <= high
    ]

    def inclination(a):
        return degrees(acos(lat * sin(radians(a))))

    a = min(candidates, key=lambda a: abs(inclination(a) - target))
    return a, inclination(a)


def state(el, hours):
    a = el["a"] * (149597870.7 if el["parent"] == "sun" else 1)
    if el["period_hours"] <= 0:
        raise ValueError("stationary surface point")
    n = tau / el["period_hours"]
    m = (radians(el["mean_anomaly_0_deg"]) + n * hours) % tau
    e = el["e"]
    E = m if e < 0.8 else pi
    for _ in range(24):
        E -= (E - e * sin(E) - m) / (1 - e * cos(E))
    i, node, w = [
        radians(el[k]) for k in ("inc_deg", "lon_asc_node_deg", "arg_periapsis_deg")
    ]

    def rotate(x, y):
        u = x * cos(w) - y * sin(w)
        v = x * sin(w) + y * cos(w)
        return (
            u * cos(node) - v * cos(i) * sin(node),
            u * sin(node) + v * cos(i) * cos(node),
            v * sin(i),
        )

    b = a * sqrt(1 - e * e)
    rate = n / 3600 / (1 - e * cos(E))
    return rotate(a * (cos(E) - e), b * sin(E)), rotate(
        -a * sin(E) * rate, b * cos(E) * rate
    )


def lambert(start, end, seconds, mu):
    """Universal variables, short arc, zero revolutions."""
    r, s = hypot(*start), hypot(*end)
    cosine = sum(x * y for x, y in zip(start, end)) / (r * s)
    if abs(cosine) >= 1 - 1e-12 or seconds <= 0:
        raise ValueError("degenerate geometry")
    A = sqrt(r * s * (1 + cosine))

    def evaluate(z):
        u = sqrt(abs(z))
        if u < 1e-4:
            C, S = 0.5 - z / 24, 1 / 6 - z / 120
        elif z > 0:
            C, S = (1 - cos(u)) / z, (u - sin(u)) / u**3
        else:
            C, S = (cosh(u) - 1) / (-z), (sinh(u) - u) / u**3
        y = r + s + A * (z * S - 1) / sqrt(C)
        if y <= 0:
            return 0, y
        return ((y / C) ** 1.5 * S + A * sqrt(y)) / sqrt(mu), y

    low, high = -1024, tau**2
    for _ in range(85):
        z = (low + high) / 2
        t, y = evaluate(z)
        if abs(t - seconds) < 1e-8 * seconds:
            break
        if t < seconds:
            low = z
        else:
            high = z
    else:
        raise ValueError("no solution")
    f, g, d = 1 - y / r, A * sqrt(y / mu), 1 - y / s
    return tuple((b - f * a) / g for a, b in zip(start, end)), tuple(
        (d * b - a) / g for a, b in zip(start, end)
    )


def burn(excess, mu, radius):
    return sqrt(excess**2 + 2 * mu / radius) - sqrt(mu / radius)


def best(
    origin,
    destination,
    departures,
    durations,
    mu,
    departure_parking=None,
    arrival_parking=None,
):
    """Optional (mu, radius) parking orbits apply Oberth ejection/capture."""
    if origin["parent"] != destination["parent"]:
        raise ValueError("common parent required")
    winner = None
    durations = list(durations)
    for depart in departures:
        x, v = state(origin, depart)
        for duration in durations:
            if not 1 <= duration <= 200000:
                continue
            y, w = state(destination, depart + duration)
            try:
                a, b = lambert(x, y, duration * 3600, mu)
            except ValueError:
                continue
            out, inbound = dist(a, v), dist(b, w)
            if departure_parking:
                out = burn(out, *departure_parking)
            if arrival_parking:
                inbound = burn(inbound, *arrival_parking)
            if winner is None or out + inbound < winner["dv_kms"]:
                winner = {
                    "depart_hours": depart,
                    "tof_hours": duration,
                    "dv_kms": out + inbound,
                }
    if winner is None:
        raise ValueError("no feasible window")
    return winner
