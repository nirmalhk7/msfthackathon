"""Monte Carlo dispersion sweep: python -m ground.sweep [payload_t] [seeds]"""
import collections
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .twin import Env, fly_ascent, fly_booster

SW = Path(__file__).parent / "flightsw"


def one(job):
    seed, wind, payload = job
    env = Env.dispersed(seed, wind_ms=wind)
    up = fly_ascent((SW / "ascent.py").read_text(), payload_t=payload, env=env)
    down = fly_booster((SW / "booster.py").read_text(), env=env, start=up.separation) if up.separation else None
    return wind, up.outcome, up.detail["fuel_left_t"], down.outcome if down else "no_separation"


def sweep(payload=13.5, seeds=25, winds=(0, 10, 20, 25, 30, 40)):
    jobs = [(s, w, payload) for w in winds for s in range(seeds)]
    with ProcessPoolExecutor() as pool:
        rows = list(pool.map(one, jobs))
    for wind in winds:
        part = [r for r in rows if r[0] == wind]
        good = [r[2] for r in part if r[1] == "success"]
        print(f"wind {wind:>3} m/s  ascent {dict(collections.Counter(r[1] for r in part))}  "
              f"booster {dict(collections.Counter(r[3] for r in part))}  "
              f"min fuel left {min(good, default=0):.1f} t")


if __name__ == "__main__":
    sweep(float(sys.argv[1]) if len(sys.argv) > 1 else 13.5, int(sys.argv[2]) if len(sys.argv) > 2 else 25)
