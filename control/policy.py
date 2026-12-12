"""Deterministic policy checks that run before any call that can cost money.

Every paid or game-changing call goes through `check_actions` (action batches) or
`check_teststand` (HITL stands). A failed check raises PolicyBlock and nothing is sent.
No LLM is involved; every rule is plain code.

Checks:
  1. Server version: live /SKILL.md must match data/policy.json "verified_version".
     Run 5 lost $2,000 because the server moved to v18.3 and stopped sending a sensor.
     A mismatch blocks everything except test stands (they are how we re-verify).
  2. Action shape: kind exists in the live /v1/schema, required fields present, no unknown
     fields (an unknown field rejects the whole batch).
  3. Money: test-stand spend stays inside the approved budget in data/policy.json;
     builds and fuel stay under per-call caps; cash after the call stays above the floor.
  4. Launch: azimuth inside the spaceport corridor; weather_override never true.
  5. Flight program: lints clean, fits 24,576 B, and flies in the exact sim at the planned
     payload with the sensors the live server is known not to send removed.

  python3 control/policy.py            # show policy state and run checks 1 and 5
"""
import itertools
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POLICY = os.path.join(ROOT, "data", "policy.json")
LEDGER = os.path.join(ROOT, "data", "spend_ledger.jsonl")
API = "https://space-race.durableintel.com"
DEFAULT = {
    "verified_version": "v18.3",
    "missing_sensors": ["body_mu_m3_s2"],      # seen missing on the live server (run 5)
    "teststand_budget_usd": 10000.0,           # user approval, Dec 12
    "teststand_spent_before_ledger_usd": 8750.0,
    "max_build_usd": 360000.0,
    "max_fuel_usd": 120000.0,
    "min_cash_after_usd": 3000000.0,
    "azimuth_corridor": [-20.0, 95.0],         # earth_saxavord, /v1/catalog
    "teststand_fee_usd": {"flight": 2000.0, "autonomy": 750.0},
}


class PolicyBlock(Exception):
    pass


def policy():
    p = dict(DEFAULT)
    if os.path.exists(POLICY):
        p.update(json.load(open(POLICY)))
    return p


def _get(path):
    with urllib.request.urlopen(API + path, timeout=20) as r:   # free, unauthenticated
        return r.read().decode()


def live_version():
    m = re.search(r"Space Race `?(v[0-9.]+)", _get("/SKILL.md")[:300])
    return m.group(1) if m else "unknown"


_schema = {}


def schema():
    if not _schema:
        for a in json.loads(_get("/v1/schema"))["actions"]:
            _schema[a["kind"]] = a
    return _schema


def spent():
    total = policy()["teststand_spent_before_ledger_usd"]
    if os.path.exists(LEDGER):
        for line in open(LEDGER):
            total += json.loads(line)["usd"]
    return total


def record_spend(what, usd):
    with open(LEDGER, "a") as f:
        f.write(json.dumps({"what": what, "usd": usd}) + "\n")


def check_version(allow_mismatch=False):
    v, want = live_version(), policy()["verified_version"]
    if v != want and not allow_mismatch:
        raise PolicyBlock("server is %s but we verified against %s: re-run a test stand first" % (v, want))
    return v


def check_actions(actions, cash=None):
    """Validate one action batch before POST /v1/company/actions."""
    p = policy()
    check_version()
    if not 1 <= len(actions) <= 64:
        raise PolicyBlock("batch size %d outside 1..64" % len(actions))
    sc = schema()
    for a in actions:
        k = a.get("kind")
        if k not in sc:
            raise PolicyBlock("unknown action kind %r" % k)
        allowed = set(sc[k]["fields"]) | {"kind"}
        extra = set(a) - allowed
        missing = [f for f in sc[k].get("required", []) if f not in a]
        if extra or missing:
            raise PolicyBlock("%s: unknown fields %s, missing %s" % (k, sorted(extra), missing))
        if k == "launch_transit":
            lo, hi = p["azimuth_corridor"]
            az = a.get("launch_azimuth_deg")
            if az is None or not lo <= az <= hi:
                raise PolicyBlock("launch azimuth %r outside corridor %s" % (az, p["azimuth_corridor"]))
            if a.get("weather_override"):
                raise PolicyBlock("weather_override is never allowed")
    builds = [a for a in actions if a["kind"] == "build_assembly" and not a.get("use_local_fabrication")]
    if builds and not all(a.get("insured") for a in builds):
        raise PolicyBlock("every build must be insured")
    return True


def check_spend(usd, kind, cash):
    p = policy()
    cap = {"build": p["max_build_usd"], "fuel": p["max_fuel_usd"]}[kind]
    if usd > cap:
        raise PolicyBlock("%s spend $%.0f over cap $%.0f" % (kind, usd, cap))
    if cash is None or cash - usd < p["min_cash_after_usd"]:
        raise PolicyBlock("cash after %s would be below $%.0f (cash %r)" % (kind, p["min_cash_after_usd"], cash))


def check_flight_program(source, payload_t=0.0, shears=(0, 20, 30), min_fuel_t=5.0):
    """Lint + size + exact-sim flight at the payload, with known-missing sensors removed."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    sys.path.insert(0, os.path.join(ROOT, "physics"))
    import vm_lint
    import exact_sim as X
    if len(source.encode()) > 24576:
        raise PolicyBlock("program is %d B, limit 24,576" % len(source.encode()))
    problems = vm_lint.lint(source)
    if problems:
        raise PolicyBlock("lint: %s" % problems[:3])
    drop = policy()["missing_sensors"]
    fn = X.load_step(source)

    def live_like(t, m):
        t = dict(t)
        for k in drop:
            t.pop(k, None)
        return fn(t, m)
    worst = None
    for shear, td, ad, wd in itertools.product(shears, (0.99, 1.01), (0.985, 1.015), (-1, 1)):
        try:
            r = X.Flight(-15.7, shear, payload_t=payload_t, thrust_disp=td, atm_disp=ad, wind_disp=wd).run(live_like)
        except Exception as e:   # the server reports this as script_error and still charges the fee
            raise PolicyBlock("program crashes in sim: %s: %s" % (type(e).__name__, e))
        if r["outcome"] != "success" or r["propellant_remaining_t"] < min_fuel_t:
            raise PolicyBlock("sim fails at shear %s: %s %s" % (shear, r["outcome"], r.get("diagnostic")))
        worst = min(worst or 1e9, r["propellant_remaining_t"])
    return worst


def check_teststand(kind, request):
    """Before POST /v1/company/test-stand/<kind>: budget, version note, program checks."""
    p = policy()
    fee = p["teststand_fee_usd"][kind]
    if spent() + fee > p["teststand_budget_usd"]:
        raise PolicyBlock("test stand $%.0f would take spend to $%.0f, over the approved $%.0f"
                          % (fee, spent() + fee, p["teststand_budget_usd"]))
    check_version(allow_mismatch=True)
    if kind == "flight":
        check_flight_program(request["script"], request.get("payload_mass_t", 0.0))
    else:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import vm_lint
        code = request.get("code") or ""
        if len(code.encode()) > 24576 or vm_lint.lint(code):
            raise PolicyBlock("site program fails size or lint")
    return fee


if __name__ == "__main__":
    p = policy()
    print("live server:", live_version(), "| verified:", p["verified_version"])
    print("test-stand spend: $%.0f of $%.0f" % (spent(), p["teststand_budget_usd"]))
    src = open(os.path.join(ROOT, "flight", "ascent.py")).read()
    print("flight/ascent.py at 9.8 t, sensors %s removed: OK, least fuel %.1f t"
          % (p["missing_sensors"], check_flight_program(src, 9.8)))
