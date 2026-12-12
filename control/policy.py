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
  6. Drift: a money-committing action (build, fuel buy, refuel, Earth launch) is checked against
     the conditions recorded when a human approved. If the decision is stale or the world moved
     too far (debris, price, value of the plan), it stops and asks for a fresh --approve.
     Protective actions (deploy, bind, upload, set_policy) are never blocked by this.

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
    # Rule 6. 1 tick = 2.5 s, so 240 ticks = 10 minutes of real time.
    "drift": {"max_age_ticks": 240,          # older decision = re-decide
              "max_debris_t": 2.0,            # launch gate: under 2 t at the target, live catalog
              "min_ticks_left": 900,          # ~37 min before the scoring tick to earn anything
              "max_debris_rise_t": 1.0,       # break-even at leo_return is ~0.5-1.7 t
              "max_risk_rise_pct": 30.0,      # collision risk swing at the destination
              "max_price_drop_pct": 20.0,     # beamed-energy clearing price
              "min_ev_fraction": 0.5,         # re-scored EV must keep half the approved EV
              "min_ev_usd": 0.0},             # and stay positive
}

# Actions that commit money or hardware. Everything else (deploy_kit, bind_*, upload_*,
# set_policy, repack) protects what we already own and is never held back by drift.
COMMIT_KINDS = {"build_assembly", "refuel_assembly", "launch_transit", "build_earth_pad"}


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
            orbital = az is None and a.get("tof_hours") is not None   # orbit-to-orbit: tof, no azimuth
            if not orbital and (az is None or not lo <= az <= hi):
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


# Earth orbit shell inclinations (/docs/physics node table). The server ends every Earth
# launch with an upper-stage plane-change burn from the achieved inclination to this one.
NODE_INC_DEG = {"sso_polar": 97.6, "leo_return": 51.64, "leo_freeflyer": 28.5,
                "leo_equatorial": 2.5, "meo_ring": 55.0}


def plane_change_burn_t(flight, az, target_inc, fuel_left_t):
    """Propellant (t) and dv (m/s) of the server's plane-change burn after orbit insertion."""
    import math
    import exact_sim as X
    inc = math.degrees(math.acos(math.cos(math.radians(X.SAXAVORD["lat"])) * math.sin(math.radians(az))))
    dv = 2.0 * X.V_CIRC_EARTH * math.sin(math.radians(abs(inc - target_inc)) / 2.0)
    st = flight.stages[flight.stage]
    dry = flight.mass_t() - fuel_left_t
    return dry * (math.exp(dv / (X.isp_vac(st) * X.G0)) - 1.0), dv


def is_commit(action):
    if action.get("kind") == "spot_trade":
        return (action.get("delta_tonnes") or 0) > 0       # buying; selling is not a commitment
    return action.get("kind") in COMMIT_KINDS


def check_drift(decision, now, limits=None):
    """Pure rule 6: compare conditions at approval (`decision`) with conditions now.
    Returns a list of reasons; empty means still within limits. No I/O."""
    lim = dict(DEFAULT["drift"], **(limits or policy().get("drift", {})))
    if not decision:
        return ["no approved decision on record: run with --approve to decide on current conditions"]
    why = []
    age = (now.get("tick") or 0) - (decision.get("tick") or 0)
    if age > lim["max_age_ticks"]:
        why.append("decision is %d ticks old (limit %d)" % (age, lim["max_age_ticks"]))
    left = now.get("ticks_left")
    if left is not None and left < lim["min_ticks_left"]:
        why.append("only %d ticks before the scoring tick (need %d)" % (left, lim["min_ticks_left"]))
    if now.get("dest") != decision.get("dest"):
        why.append("destination changed %s -> %s" % (decision.get("dest"), now.get("dest")))
    d0, d1 = decision.get("debris_t") or 0.0, now.get("debris_t")
    if d1 is None:
        why.append("no debris reading for %s" % now.get("dest"))
    else:
        if d1 > lim["max_debris_t"]:
            why.append("debris %.1f t > %.1f t" % (d1, lim["max_debris_t"]))
        if d1 - d0 > lim["max_debris_rise_t"]:
            why.append("debris rose %.1f -> %.1f t (limit +%.1f)" % (d0, d1, lim["max_debris_rise_t"]))
    r0, r1 = decision.get("risk_pct") or 0.0, now.get("risk_pct") or 0.0
    if r1 - r0 > lim["max_risk_rise_pct"]:
        why.append("collision risk rose %.0f%% -> %.0f%%" % (r0, r1))
    p0, p1 = decision.get("price") or 0.0, now.get("price") or 0.0
    if p0 and (p0 - p1) / p0 * 100 > lim["max_price_drop_pct"]:
        why.append("price fell $%.0f -> $%.0f (limit -%.0f%%)" % (p0, p1, lim["max_price_drop_pct"]))
    e0, e1 = decision.get("ev"), now.get("ev")
    if e1 is None:
        why.append("could not re-score the plan")
    else:
        if e1 < lim["min_ev_usd"]:
            why.append("plan EV is now $%.0fk (< $%.0fk)" % (e1 / 1e3, lim["min_ev_usd"] / 1e3))
        elif e0 and e0 > 0 and e1 < lim["min_ev_fraction"] * e0:
            why.append("plan EV fell $%.0fk -> $%.0fk (keep >= %.0f%%)" % (e0 / 1e3, e1 / 1e3,
                                                                       lim["min_ev_fraction"] * 100))
    return why


def check_flight_program(source, payload_t=0.0, shears=(0, 20, 30), min_fuel_t=5.0, az=-15.7, dest=None):
    """Lint + size + exact-sim flight at the payload, with known-missing sensors removed.
    With dest, the fuel margin is counted after the plane-change burn into that node's shell."""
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
            f = X.Flight(az, shear, payload_t=payload_t, thrust_disp=td, atm_disp=ad, wind_disp=wd)
            r = f.run(live_like)
        except Exception as e:   # the server reports this as script_error and still charges the fee
            raise PolicyBlock("program crashes in sim: %s: %s" % (type(e).__name__, e))
        if r["outcome"] != "success":
            raise PolicyBlock("sim fails at shear %s: %s %s" % (shear, r["outcome"], r.get("diagnostic")))
        left = r["propellant_remaining_t"]
        if dest in NODE_INC_DEG:
            burn, dv = plane_change_burn_t(f, az, NODE_INC_DEG[dest], left)
            left -= burn
        if left < min_fuel_t:
            raise PolicyBlock("sim at shear %s leaves %.1f t after the %s plane change (need %.1f t)"
                              % (shear, left, dest, min_fuel_t))
        worst = min(worst or 1e9, left)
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
