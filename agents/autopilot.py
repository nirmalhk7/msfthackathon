"""Autopilot: no human in the loop. It approves its own launch only when every deterministic
gate is GO, and the drift guard re-checks each money-committing step at the moment it is sent.

Every --every seconds (default 10 s = 4 ticks):
  1. Score each flyable (design, destination) on fresh conditions: control/conditions.py.
  2. GO for a candidate = all of policy.check_drift's absolute rules pass (debris < 2 t on the live
     catalog, EV > 0, >= 900 ticks to the scoring tick) AND cash minus the mission cost stays
     above the floor in data/policy.json.
  3. GO on 3 checks in a row (debris readings swing) -> start control/mission.py with --approve
     build --approve launch. That records the decision; build, fuel, refuel and launch are each
     re-checked against it and STOP if the world moved.
  4. If the mission stops before launch, it is re-approved only when the gates are GO again.
     If it stops after launch (deploy/bind), it is resumed at once: protective steps are never gated.
  5. At most --max-missions launches per run.

No model is in the money path. Every evaluation is one JSON line in data/autopilot.log.

  python3 agents/autopilot.py --dry          # evaluate and log only, never start a mission
  python3 agents/autopilot.py                # live
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "control"))
sys.path.insert(0, os.path.join(ROOT, "agents"))
import conditions   # noqa: E402
import designs      # noqa: E402
import policy       # noqa: E402
import strategist as S   # noqa: E402
sys.argv, _argv = sys.argv[:1], sys.argv     # first_launch must not parse our flags on import
import first_launch as F   # noqa: E402
sys.argv = _argv

# Venture Credit (catalog economy.company): 2% origination + 0.015%/tick, deducted from NEV.
CREDIT_FEE, CREDIT_RATE = 0.02, 0.00015


def cfg():
    """data/policy.json "autopilot": speed, mission count and credit cap (read live each loop)."""
    d = {"every_s": 3.0, "streak": 2, "max_missions": 3, "max_credit_usd": 1000000.0, "repay_buffer_usd": 100000.0}
    d.update(policy.policy().get("autopilot", {}))
    return d

LOG = os.path.join(ROOT, "data", "autopilot.log")
STATE = os.path.join(ROOT, "data", "autopilot_state.json")
PY = os.path.join(ROOT, ".venv", "bin", "python")
ROCKET_USD, FUEL_USD = 199089 * 1.08, 95000.0
# Flyable from our pad with today's launch code (strategist ROUTES with cmd=True).
CANDIDATES = [(d, dest) for d in ("twin", "single") if designs.DESIGNS[d].get("earth_buildable", True)
              and designs.DESIGNS[d].get("autopilot", True)
              for dest, r in S.ROUTES.items() if r["cmd"]]


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def log(event, **kw):
    rec = dict(ts=now(), event=event, **kw)
    line = json.dumps(rec, default=str)
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load():
    return json.load(open(STATE)) if os.path.exists(STATE) else {"missions": [], "go_streak": {}}


def save(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE)


def mission_usd(design):
    return designs.build_usd(design) + ROCKET_USD + FUEL_USD


def recent_debris(dest, ticks=200):
    """Mean debris at `dest` over the last `ticks` ticks, from our own evaluate log. A satellite
    lives through the average, not through the clean moment it was launched in."""
    seen = {}
    if os.path.exists(LOG):
        for line in open(LOG).readlines()[-4000:]:
            r = json.loads(line)
            if r.get("event") != "evaluate":
                continue
            rows = [{"c": r["best"], "debris_t": r["debris_t"]}] + (r.get("others") or [])
            for o in rows:
                if o["c"].endswith("@" + dest) and o.get("debris_t") is not None:
                    seen[r["tick"]] = o["debris_t"]
    if not seen:
        return None
    hi = max(seen)
    vals = [v for t, v in seen.items() if t > hi - ticks]
    return sum(vals) / len(vals)


def evaluate(only=None, credit_drawn=0.0):
    """Score every candidate (or just `only`) on fresh conditions; best-first with the gate result.
    A cash shortfall under the floor can be borrowed, if the plan still pays after fee + interest."""
    floor = policy.policy()["min_cash_after_usd"]
    room = max(0.0, cfg()["max_credit_usd"] - credit_drawn)
    out = []
    for key, dest in ([only] if only else CANDIDATES):
        d = designs.DESIGNS[key]
        cost = mission_usd(d)
        avg = recent_debris(dest)
        snap = conditions.snapshot(dest, d, cost, debris_for_ev=avg)
        snap["debris_avg_t"] = round(avg, 2) if avg is not None else None
        why = policy.check_drift(snap, snap)          # same snapshot twice = absolute rules only
        borrow, ev_net = 0.0, snap["ev"]
        short = floor - (snap["cash"] - cost)
        if short > 0:
            borrow = round(short + 20000.0, -3)        # small cushion for fees between ticks
            interest = borrow * (CREDIT_FEE + CREDIT_RATE * (snap.get("ticks_left") or 0))
            ev_net = (snap["ev"] or 0) - interest
            if borrow > room:
                why.append("needs $%.0fk credit, only $%.0fk room" % (borrow / 1e3, room / 1e3))
            elif ev_net <= 0:
                why.append("financed EV $%.0fk <= 0 after $%.0fk interest" % (ev_net / 1e3, interest / 1e3))
        out.append({"design": key, "dest": dest, "az": S.ROUTES[dest]["az"], "cost": round(cost),
                    "borrow": borrow, "ev_net": round(ev_net or 0), "go": not why, "why": why, **snap})
    out.sort(key=lambda c: (not c["go"], -(c["ev_net"] or -1e12)))
    return out


def mission_file(name):
    return os.path.join(ROOT, "data", "mission_%s.json" % name)


def mission_status(name):
    p = mission_file(name)
    if not os.path.exists(p):
        return {}
    st = json.load(open(p))
    steps = st.get("steps", {})
    failed = next((k for k, v in steps.items() if v.get("status") == "failed"), None)
    return {"launched": bool(st.get("launched")), "satellite_bound": bool(st.get("satellite_bound")),
            "failed": failed, "detail": steps.get(failed, {}).get("detail") if failed else None,
            "done": steps.get("monitor", {}).get("status") == "done",
            "waiting": next((k for k, v in steps.items() if v.get("status") == "waiting_approval"), None)}


def mission_running(name):
    """True if a mission.py for this name is already running (e.g. it outlived an autopilot restart)."""
    r = subprocess.run(["pgrep", "-f", "mission.py run --name %s " % name], capture_output=True, text=True)
    return bool(r.stdout.strip())


def start_mission(m, approve, dry):
    if mission_running(m["name"]):
        log("mission_already_running", name=m["name"])
        return None
    args = [PY, "-u", os.path.join(ROOT, "control", "mission.py"), "run", "--name", m["name"],
            "--design", m["design"], "--dest", m["dest"], "--azimuth", str(m["az"])]
    for a in approve:
        args += ["--approve", a]
    log("mission_start", name=m["name"], approve=approve, cmd=" ".join(args[2:]), dry=dry)
    if dry:
        return None
    out = open(os.path.join(ROOT, "data", "mission_%s.out" % m["name"]), "a")
    return subprocess.Popen(args, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)


def credit(kind, amount, st):
    """draw_credit / repay_credit through the policy layer, confirmed by its receipt."""
    s0 = F.max_seq()
    F.post_actions([{"kind": kind, "amount": float(amount)}], "bnl-auto-%s-%d-%d" % (kind, int(amount), s0))
    r = F.first_receipt(s0, ["credit", "repa", "draw"], timeout=40)
    ok = bool(r.get("ok"))
    log(kind, amount=amount, ok=ok, receipt=r.get("summary"))
    if ok:
        st["credit_drawn"] = st.get("credit_drawn", 0.0) + (amount if kind == "draw_credit" else -amount)
        save(st)
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry", action="store_true", help="evaluate and log only")
    ap.add_argument("--every", type=float, help="seconds between checks (default: policy autopilot.every_s)")
    a = ap.parse_args()
    st = load()
    proc = None
    log("autopilot_start", dry=a.dry, candidates=CANDIDATES, limits=policy.policy().get("drift"), autopilot=cfg(),
        floor=policy.policy()["min_cash_after_usd"], scoring_tick=S.scoring_tick())
    while True:
        c = cfg()
        a.every_eff = a.every or c["every_s"]
        try:
            active = next((m for m in st["missions"] if not m.get("closed")), None)
            if active and ((proc is not None and proc.poll() is None) or mission_running(active["name"])):
                time.sleep(a.every_eff)               # mission running: it gates itself
                continue
            if active:
                ms = mission_status(active["name"])
                if ms.get("done"):
                    active["closed"] = "earning"
                    log("mission_done", name=active["name"], status=ms)
                    save(st)
                    continue
                if ms.get("launched") and not ms.get("satellite_bound"):
                    log("resume_protect", name=active["name"], status=ms)   # deploy/bind are never gated
                    proc = start_mission(active, [], a.dry)
                    time.sleep(a.every_eff)
                    continue
                if ms.get("launched"):
                    active["monitor_runs"] = active.get("monitor_runs", 0) + 1
                    if active["monitor_runs"] > 3:
                        active["closed"] = "in_orbit_no_income_yet"
                        log("mission_closed", name=active["name"], status=ms)
                        save(st)
                        continue
                    proc = start_mission(active, [], a.dry)                 # monitor step (free)
                    save(st)
                    time.sleep(a.every_eff)
                    continue
            drawn = st.get("credit_drawn", 0.0)
            if not active and drawn > 0:          # nothing in flight: pay credit back from spare cash
                cash = (F.latest_pulse() or {}).get("cash") or 0
                spare = cash - policy.policy()["min_cash_after_usd"] - c["repay_buffer_usd"]
                if spare > 10000:
                    credit("repay_credit", round(min(drawn, spare), -3), st)
            cands = evaluate((active["design"], active["dest"]) if active else None, drawn)
            best = cands[0]
            key = "%s@%s" % (best["design"], best["dest"])
            streak = st["go_streak"].get(key, 0) + 1 if best["go"] else 0
            st["go_streak"] = {key: streak} if best["go"] else {}
            log("evaluate", best=key, go=best["go"], streak=streak, tick=best["tick"], debris_t=best["debris_t"],
                price=best["price"], ev=best["ev"], debris_avg_t=best["debris_avg_t"], borrow=best["borrow"], ev_net=best["ev_net"], credit_drawn=drawn, ticks_left=best["ticks_left"], why=best["why"],
                others=[{"c": "%s@%s" % (c["design"], c["dest"]), "go": c["go"], "ev": c["ev"],
                         "debris_t": c["debris_t"]} for c in cands[1:]])
            launched_count = sum(1 for m in st["missions"] if m.get("closed") != "aborted_pre_build")
            if best["go"] and streak >= c["streak"]:
                if active:      # stopped before launch: re-decide on today's conditions
                    proc = start_mission(active, ["build", "launch"], a.dry)
                elif launched_count < c["max_missions"]:
                    if best["borrow"] and not a.dry and not credit("draw_credit", best["borrow"], st):
                        st["go_streak"] = {}
                        save(st)
                        time.sleep(a.every_eff)
                        continue
                    if best["borrow"]:
                        time.sleep(6)             # let the next telemetry pulse show the cash
                    m = {"name": "auto%d" % (len(st["missions"]) + 1), "design": best["design"],
                         "dest": best["dest"], "az": best["az"], "started_tick": best["tick"]}
                    st["missions"].append(m)
                    proc = start_mission(m, ["build", "launch"], a.dry)
                    if a.dry:
                        st["missions"].pop()
                st["go_streak"] = {}
            save(st)
        except Exception as e:      # never die silently: log and keep watching
            log("error", error="%s: %s" % (type(e).__name__, e))
        time.sleep(a.every_eff)


if __name__ == "__main__":
    main()
