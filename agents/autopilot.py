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

LOG = os.path.join(ROOT, "data", "autopilot.log")
STATE = os.path.join(ROOT, "data", "autopilot_state.json")
PY = os.path.join(ROOT, ".venv", "bin", "python")
ROCKET_USD, FUEL_USD = 199089 * 1.08, 95000.0
# Flyable from our pad with today's launch code (strategist ROUTES with cmd=True).
CANDIDATES = [(d, dest) for d in ("twin", "single") for dest, r in S.ROUTES.items() if r["cmd"]]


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


def evaluate(only=None):
    """Score every candidate (or just `only`) on fresh conditions; best-first with the gate result."""
    floor = policy.policy()["min_cash_after_usd"]
    out = []
    for key, dest in ([only] if only else CANDIDATES):
        d = designs.DESIGNS[key]
        cost = mission_usd(d)
        snap = conditions.snapshot(dest, d, cost)
        why = policy.check_drift(snap, snap)          # same snapshot twice = absolute rules only
        if snap["cash"] - cost < floor:
            why.append("cash $%.0f - mission $%.0fk < floor $%.0f" % (snap["cash"], cost / 1e3, floor))
        out.append({"design": key, "dest": dest, "az": S.ROUTES[dest]["az"], "cost": round(cost),
                    "go": not why, "why": why, **snap})
    out.sort(key=lambda c: (not c["go"], -(c["ev"] or -1e12)))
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


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry", action="store_true", help="evaluate and log only")
    ap.add_argument("--every", type=float, default=10.0)
    ap.add_argument("--streak", type=int, default=3, help="consecutive GO checks before launching")
    ap.add_argument("--max-missions", type=int, default=1)
    a = ap.parse_args()
    st = load()
    proc = None
    log("autopilot_start", dry=a.dry, candidates=CANDIDATES, limits=policy.policy().get("drift"),
        floor=policy.policy()["min_cash_after_usd"], scoring_tick=S.scoring_tick())
    while True:
        try:
            active = next((m for m in st["missions"] if not m.get("closed")), None)
            if active and ((proc is not None and proc.poll() is None) or mission_running(active["name"])):
                time.sleep(a.every)               # mission running: it gates itself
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
                    time.sleep(a.every)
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
                    time.sleep(a.every)
                    continue
            cands = evaluate((active["design"], active["dest"]) if active else None)
            best = cands[0]
            key = "%s@%s" % (best["design"], best["dest"])
            streak = st["go_streak"].get(key, 0) + 1 if best["go"] else 0
            st["go_streak"] = {key: streak} if best["go"] else {}
            log("evaluate", best=key, go=best["go"], streak=streak, tick=best["tick"], debris_t=best["debris_t"],
                price=best["price"], ev=best["ev"], ticks_left=best["ticks_left"], why=best["why"],
                others=[{"c": "%s@%s" % (c["design"], c["dest"]), "go": c["go"], "ev": c["ev"],
                         "debris_t": c["debris_t"]} for c in cands[1:]])
            launched_count = sum(1 for m in st["missions"] if m.get("closed") != "aborted_pre_build")
            if best["go"] and streak >= a.streak:
                if active:      # stopped before launch: re-decide on today's conditions
                    proc = start_mission(active, ["build", "launch"], a.dry)
                elif launched_count < a.max_missions:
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
        time.sleep(a.every)


if __name__ == "__main__":
    main()
