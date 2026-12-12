"""Keep launching heavy GEO satellites until money, time or the server says stop.

  .venv/bin/python -u agents/geo_loop.py            # runs forever; log data/geo_loop.log

Each mission is control/geo_heavy.py (resumable journal data/mission_geoN.json). Hard rules:
  * only one mission at a time; a mission is resumed, never restarted, after a failure
  * no funds (cash + unused credit line < quote): wait for satellite income, then retry
  * stop for good when: ticks left < 1200 (a satellite no longer pays back), geo_ring debris > 2 t,
    the same mission fails 3 times in a step after money is spent, or the server refuses a build/credit
  * policy.check_actions and the GEO guard still check every send (inside geo_heavy)
"""
import datetime as dt
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "data", "geo_loop.log")
PY = os.path.join(ROOT, ".venv", "bin", "python")
START_N = int(os.environ.get("GEO_START", "5"))
FIRST_PICKUP = os.environ.get("FIRST_PICKUP", "")   # geo4's kit, repacked in leo_equatorial
MIN_TICKS_LEFT, END_TICK = 1200, 10080
MAX_SATS = int(os.environ.get("GEO_MAX_SATS", "12"))   # user: stop at ~10-15 earning GEO satellites


def log(event, **kw):
    line = json.dumps(dict({"ts": dt.datetime.now().isoformat(timespec="seconds"), "event": event}, **kw))
    print(line, flush=True)
    open(LOG, "a").write(line + "\n")


def state(name):
    p = os.path.join(ROOT, "data", "mission_%s.json" % name)
    return json.load(open(p)) if os.path.exists(p) else {}


def pulse():
    sys.path.insert(0, os.path.join(ROOT, "control"))
    sys.argv = sys.argv[:1]
    import first_launch as F
    return F.latest_pulse()


def tick():
    return pulse().get("_tick") or 0


def geo_sats():
    """Our healthy, powered satellites at geo_ring."""
    return [a["assembly_id"] for a in pulse().get("assemblies") or []
            if a.get("node_id") == "geo_ring" and (a.get("label") or "").startswith("bnl-geo-power")
            and (a.get("health") or 0) > 0.5 and not a.get("has_fault")]


HAIRCUT = 0.8          # market risk: the beamed price is saturated and still sliding
CREDIT_RATE = 0.00015  # per tick; money not spent on a satellite repays the loan instead
LEAD = 25              # ticks from funding to the new satellite earning at GEO


def per_sat_income(window=20):
    """Measured beamed income per GEO satellite per tick over the last `window` ticks."""
    import sqlite3
    con = sqlite3.connect(os.path.join(ROOT, "data", "recorder.sqlite"))
    rows = con.execute("select tick, json_extract(data_json,'$.beamed_power_revenue_usd') from packets "
                       "where kind='telemetry_pulse' order by seq desc limit 400").fetchall()
    per = {}
    for t, v in rows:
        if v is not None:
            per.setdefault(t, v)
    ticks = sorted(per)
    deltas = [per[b] - per[a] for a, b in zip(ticks, ticks[1:]) if b == a + 1]
    paid = [x for x in deltas if x > 0][-window:]     # skip flare ticks (CME: beaming pays $0)
    if not paid:
        return 0.0
    paid.sort()
    n = max(1, len(geo_sats()))
    return paid[len(paid) // 2] / n


def profit_check():
    """Launch the next satellite only if what it adds (less the price it knocks off the rest)
    beats its cost plus the interest that cash would have saved on the loan."""
    import importlib
    sys.path.insert(0, os.path.join(ROOT, "physics"))
    sys.path.insert(0, os.path.join(ROOT, "control"))
    import transfer as T
    H = importlib.import_module("geo_heavy")
    c = T.catalog()
    sec = ((c.get("macro_economy") or {}).get("sectors") or {}).get("beamed_energy") or {}
    R = per_sat_income()
    price, supply = sec.get("clearing_price_usd") or 1.0, sec.get("tick_world_supply") or 1.0
    d = min(0.2, (R / price) / supply)            # one satellite's MWh as a share of world supply
    N = len(geo_sats())
    T_earn = END_TICK - (c["tick"] + LEAD)
    C = H.KIT_USD + H.ROCKET_USD + H.fuel_quote() + 4000
    gain = HAIRCUT * R * (1 - (N + 1) * d) * T_earn
    cost = C * (1 + CREDIT_RATE * T_earn)
    info = {"R_per_sat": round(R), "price": round(price), "d_pct": round(100 * d, 2), "N": N,
            "ticks_earning": T_earn, "quote": round(C), "gain": round(gain), "cost_with_interest": round(cost),
            "profit": round(gain - cost)}
    return gain > cost, info


def main():
    n, fails = START_N, 0
    log("geo_loop_start", first=n, pickup=FIRST_PICKUP, max_sats=MAX_SATS)
    while True:
        name = "geo%d" % n
        sats = geo_sats()
        if len(sats) >= MAX_SATS:
            log("geo_loop_stop", reason="%d healthy GEO satellites (target %d)" % (len(sats), MAX_SATS), sats=sats)
            return
        if not (n == START_N and FIRST_PICKUP) and not state(name).get("rocket_id"):   # never strand a paid mission
            ok, info = profit_check()
            if not ok:
                log("geo_loop_stop", reason="next satellite would not pay back", mission=name, **info)
                return
            if not state(name).get("profit_logged"):
                log("profit_check", mission=name, **info)
        left = END_TICK - tick()
        if left < MIN_TICKS_LEFT:
            log("geo_loop_stop", reason="only %d ticks left" % left)
            return
        env = dict(os.environ, GEO_NAME=name)
        if n == START_N and FIRST_PICKUP:
            env["PICKUP_KIT"] = FIRST_PICKUP
        out = subprocess.run([PY, "-u", os.path.join(ROOT, "control", "geo_heavy.py"), "run"], env=env,
                             capture_output=True, text=True).stdout
        steps = state(name).get("steps") or {}
        failed = {k: v.get("detail", "") for k, v in steps.items() if v.get("status") == "failed"}
        if steps.get("deploy", {}).get("status") == "done":
            log("mission_done", mission=name, detail=steps["deploy"].get("detail"), geo_sats=len(geo_sats()))
            n, fails = n + 1, 0
            continue
        why = " ".join(failed.values()) or out[-300:]
        if "NOFUNDS" in why:
            log("waiting_for_funds", mission=name, detail=why[:200])
            time.sleep(60)
            continue
        if "GEO guard STOP" in why:
            log("geo_loop_stop", mission=name, reason=why[:300])
            return
        if "refused" in why and "finance" in failed:
            log("geo_loop_stop", mission=name, reason=why[:300])
            return
        fails += 1
        log("mission_retry", mission=name, attempt=fails, failed=failed)
        if fails >= 3:
            log("geo_loop_stop", mission=name, reason="3 failures: %s" % why[:300])
            return
        time.sleep(5)


if __name__ == "__main__":
    main()
