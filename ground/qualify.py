"""PAID hosted qualification: python -m ground.qualify --spend-usd N

Runs one request at a time, records every result, and stops at the first failure.
Without --spend-usd it only prints the plan and its price.
"""
import argparse
import json

from .client import Client
from .missions import SW
from .store import Store

FLIGHT, SITE = 2000, 750


def plan():
    read = lambda name: (SW / name).read_text()  # noqa: E731
    flight = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": "earth_saxavord",
              "launch_azimuth_deg": -15.75, "payload_mass_t": 13.2, "script": read("ascent.py"),
              "booster_script": read("booster.py")}
    runs = [("flight-nominal", FLIGHT, flight)]
    runs += [(f"flight-seed-{s}", FLIGHT, {**flight, "dispersion_seed": s, "wind_shear_ms": w})
             for s, w in ((1, 12.0), (2, 19.0))]
    runs += [(f"site-{name}", SITE, {"code": read("site_compute.py"), "scenario": name, "ticks": 72})
             for name in ("kessler_debris", "cme_storm")]
    return runs


def passed(result):
    """Accept only an explicit success field; anything unfamiliar needs a person to read it."""
    flat = [result] + [v for v in result.values() if isinstance(v, dict)]
    return any(r.get("outcome") == "success" or r.get("success") is True or r.get("passed") is True for r in flat)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spend-usd", type=int, default=0)
    budget, runs = parser.parse_args().spend_usd, plan()
    print("plan:", [(name, fee) for name, fee, _ in runs], "total", sum(fee for _, fee, _ in runs))
    if not budget:
        return
    client, store = Client(), Store()
    for name, fee, body in runs:
        if fee > budget:
            raise SystemExit("spend cap reached")
        budget -= fee
        call = client.qualify_flight if fee == FLIGHT else client.qualify_autonomy
        result = call(body)
        store.put(f"qualification:{name}", result)
        slim = {k: v for k, v in result.items() if not isinstance(v, list) or len(v) < 12}
        print(name, json.dumps(slim)[:2500])
        if not passed(result):
            raise SystemExit(f"{name} did not report success; stopping")


if __name__ == "__main__":
    main()
