"""Plain code: copies the free public endpoints into the blackboard. Needs no token and sends none."""
import json
import logging
import time
import urllib.request

from ground.config import BASE_URL

from . import industries

log = logging.getLogger("feeds")
PUBLIC = {"catalog": "/v1/catalog", "macro": "/v1/market/macro", "leaderboard": "/v1/leaderboard",
          "listings": "/v1/p2p/listings", "health": "/v1/health"}


def fetch(path):
    req = urllib.request.Request(BASE_URL + path, headers={"User-Agent": "swarm-feeds"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def trim(name, data):
    if name == "catalog":
        return {"tick": data.get("tick"), "modules": data["modules"], "recent_impacts": data["recent_impacts"],
                "active_shocks": data["active_shocks"], "recipes": data["recipes"],
                "spot_prices_earth": data["spot_prices_earth"],
                "spot_prices_by_hub": {k: v for k, v in data["spot_prices_by_hub"].items() if not k.startswith("earth")},
                "asteroids": [n["id"] for n in data["nodes"] if n["kind"] == "asteroid"],
                "nodes": [{k: n.get(k) for k in ("id", "name", "body_id", "kind", "orbital_debris_t",
                                                 "collision_risk_pct", "orbital_elements")}
                          for n in data["nodes"] if n["kind"] == "orbital"]}
    return data


def refresh(bb, fetch=fetch):
    tick, got = None, {}
    for name, path in PUBLIC.items():
        try:
            got[name] = trim(name, fetch(path))
            tick = got[name].get("tick") or tick
        except Exception as err:
            log.warning("%s unavailable: %s", name, type(err).__name__)
    for name, data in got.items():
        bb.add_snapshot(name, tick, data)
    try:
        industries.record_trends(bb)
    except (TypeError, KeyError) as err:        # a feed is missing this time; the next pass records again
        log.warning("trends not recorded: %r", err)
    return sorted(got)


def loop(bb, every=30):
    while True:
        refresh(bb)
        time.sleep(every)
