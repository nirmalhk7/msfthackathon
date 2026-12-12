"""Continuous watcher: checks everything we have in orbit once per game tick and reacts.

Reads the recorder database (free; no metered calls). For each craft off Earth it checks the
things that have hurt us before:
  health falling       debris strikes or unhandled faults (rocket 1 lost 1.6% per tick)
  brownout             power_ratio < 1: an unpowered craft cannot dodge (how rocket 1 died)
  bus temperature      outside 230..345 K
  battery draining     three ticks in a row
  impact events        "debris strike" / "KESSLER" in the event stream
and overall: income per tick, recorder gone stale, server version changed under us.

Reactions (all free game actions, sent through control/policy.py, rate-limited):
  re-bind the caretaker program    on health falling, brownout, impact, or a new craft
  set_policy duty_cycle 0          on brownout (ground backup if the onboard program is not running)
It never spends money. Alerts go to data/watchdog.log; the current picture to
data/watchdog_status.json.

  python3 control/watchdog.py                       # run forever
  python3 control/watchdog.py --replay 1875 1926    # test on recorded ticks, no actions sent
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv, _argv = sys.argv[:1], sys.argv
import first_launch as F   # noqa: E402
import policy              # noqa: E402
sys.argv = _argv

LOG = os.path.join(F.ROOT, "data", "watchdog.log")
STATUS = os.path.join(F.ROOT, "data", "watchdog_status.json")
BUS_MAX, BUS_MIN = 345.0, 230.0
REBIND_EVERY = 10        # ticks between re-binds of one craft
STALE_S = 15.0


def out(event, **kw):
    line = json.dumps(dict(ts=time.strftime("%H:%M:%S"), event=event, **kw))
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def check_craft(a, prev, hist):
    """Pure check of one craft's pulse row against its previous rows. Returns alert strings."""
    alerts = []
    if prev:
        drop = (prev.get("health") or 0) - (a.get("health") or 0)
        if drop >= 0.01:
            alerts.append("health falling %.2f -> %.2f" % (prev["health"], a["health"]))
    if (a.get("power_ratio") if a.get("power_ratio") is not None else 1.0) < 1.0:
        alerts.append("brownout power_ratio %.2f" % a["power_ratio"])
    t = a.get("bus_temp_k")
    if t is not None and not BUS_MIN <= t <= BUS_MAX:
        alerts.append("bus temperature %.0f K" % t)
    b = [h.get("battery_kwh") for h in hist[-3:]] + [a.get("battery_kwh")]
    if len(b) == 4 and all(x is not None for x in b) and b[0] > b[1] > b[2] > b[3]:
        alerts.append("battery draining %.0f -> %.0f kWh" % (b[0], b[3]))
    return alerts


def react(aid, alerts, tick, guardian, state, live):
    """Free, rate-limited reactions. Returns what was done (or would be, in replay)."""
    done = []
    serious = [x for x in alerts if not x.startswith("bus")]
    if guardian and serious and tick - state.get("rebind_" + aid, -999) >= REBIND_EVERY:
        state["rebind_" + aid] = tick
        done.append("rebind %s" % guardian)
        if live:
            F.post_actions([{"kind": "bind_site_autonomy", "assembly_id": aid, "program_id": guardian}],
                           "bnl-wd-rebind-%s-%d" % (aid, tick))
    if any(x.startswith("brownout") for x in alerts) and tick - state.get("shed_" + aid, -999) >= REBIND_EVERY:
        state["shed_" + aid] = tick
        done.append("set_policy duty_cycle 0")
        if live:
            F.post_actions([{"kind": "set_policy", "assembly_id": aid, "duty_cycle": 0.0}],
                           "bnl-wd-shed-%s-%d" % (aid, tick))
    return done


def tick_check(p, events, mem, guardian, live):
    tick = p.get("tick")
    crafts = [a for a in p.get("assemblies") or [] if not str(a.get("node_id", "")).startswith("earth")]
    report = {"tick": tick, "cash": p.get("cash"), "beamed_usd": p.get("beamed_power_revenue_usd"),
              "crafts": [], "alerts": [], "dodges": mem.get("dodges", 0)}
    last_rev = mem.get("rev")
    if last_rev is not None and p.get("beamed_power_revenue_usd") is not None:
        report["income_this_tick"] = round(p["beamed_power_revenue_usd"] - last_rev, 2)
    mem["rev"] = p.get("beamed_power_revenue_usd")
    hit = {}
    for e in events:
        msg = e.get("message") or ""
        if e.get("category") == "impact" or "KESSLER" in msg:
            for a in crafts:
                if a["assembly_id"] in msg and "evaded" in msg:
                    mem["dodges"] = mem.get("dodges", 0) + 1      # a successful dodge, not an alert
                elif a["assembly_id"] in msg:
                    hit[a["assembly_id"]] = msg[:140]
    for a in crafts:
        aid = a["assembly_id"]
        hist = mem.setdefault("hist", {}).setdefault(aid, [])
        alerts = check_craft(a, hist[-1] if hist else None, hist)
        if not hist:
            alerts.append("new craft in orbit")
        if aid in hit:
            alerts.append("IMPACT: " + hit[aid])
        hist.append({k: a.get(k) for k in ("health", "battery_kwh", "power_ratio", "bus_temp_k")})
        del hist[:-5]
        row = {k: a.get(k) for k in ("assembly_id", "label", "node_id", "health", "battery_kwh",
                                     "bus_temp_k", "power_ratio", "has_fault")}
        report["crafts"].append(row)
        if alerts:
            did = react(aid, alerts, tick, guardian, mem.setdefault("act", {}), live)
            report["alerts"].append({"craft": aid, "alerts": alerts, "did": did})
            out("ALERT", tick=tick, craft=aid, alerts=alerts, did=did, **{k: row[k] for k in
                ("health", "battery_kwh", "bus_temp_k", "power_ratio")})
    return report


def pulses(lo, hi):
    with F.db() as con:
        q = "SELECT tick, kind, data_json FROM packets WHERE tick BETWEEN ? AND ? AND kind IN " \
            "('telemetry_pulse','event') ORDER BY seq"
        return [(r["tick"], r["kind"], json.loads(r["data_json"])) for r in con.execute(q, (lo, hi))]


def replay(lo, hi, guardian):
    mem, ev, n = {}, {}, 0
    rows = pulses(lo, hi)
    for tick, kind, d in rows:
        if kind == "event":
            ev.setdefault(d.get("tick", tick), []).append(d)
    seen = set()
    for tick, kind, d in rows:
        if kind == "telemetry_pulse" and tick not in seen:
            seen.add(tick)
            n += len(tick_check(d, ev.get(tick, []), mem, guardian, live=False)["alerts"])
    print("replayed %d ticks, %d alerts" % (len(seen), n))
    return n


def run(guardian):
    mem, last_tick, last_ver, quiet = {}, None, 0, 0
    out("watchdog_start", guardian=guardian)
    while True:
        p = F.latest_pulse()
        tick = p.get("tick")
        if tick != last_tick:
            last_tick, changed = tick, time.time()
            events = [d for t, k, d in pulses(tick - 1, tick) if k == "event"]
            try:
                rep = tick_check(p, events, mem, guardian, live=True)
            except (SystemExit, policy.PolicyBlock, Exception) as e:   # never die on one bad tick
                rep = {"tick": tick, "error": "%s: %s" % (type(e).__name__, e)}
                out("ERROR", **rep)
            json.dump(rep, open(STATUS, "w"), indent=1)
            quiet += 1
            if quiet >= 24 and not rep.get("alerts"):     # heartbeat about once a minute
                quiet = 0
                out("ok", tick=tick, crafts=len(rep.get("crafts", [])), income_this_tick=rep.get("income_this_tick"),
                    cash=rep.get("cash"))
        elif time.time() - changed > STALE_S:
            out("ALERT", alerts=["recorder stale: no new tick for %.0f s" % (time.time() - changed)])
            changed = time.time()
        if time.time() - last_ver > 120:
            last_ver = time.time()
            try:
                v, want = policy.live_version(), policy.policy()["verified_version"]
                if v != want:
                    out("ALERT", alerts=["server version is %s, verified %s: paid calls are blocked" % (v, want)])
            except Exception as e:
                out("ERROR", error="version check: %s" % e)
        time.sleep(1.0)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--replay", nargs=2, type=int, metavar=("FROM_TICK", "TO_TICK"))
    ap.add_argument("--guardian", help="edge-* caretaker id; default: the mission's uploaded one")
    a = ap.parse_args()
    g = a.guardian
    m = os.path.join(F.ROOT, "data", "mission_m1.json")
    if not g and os.path.exists(m):
        g = json.load(open(m)).get("guardian_id")
    if a.replay:
        LOG_keep = LOG
        globals()["LOG"] = os.path.join(F.ROOT, "data", "watchdog_replay.log")
        replay(a.replay[0], a.replay[1], g)
        globals()["LOG"] = LOG_keep
    else:
        run(g)


if __name__ == "__main__":
    main()
