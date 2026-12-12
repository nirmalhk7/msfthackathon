"""Durable launch workflow: one resumable mission from preflight to an earning satellite.

Every step is journaled to data/mission_<name>.json before and after it runs. Kill the
process at any point and `run` again: finished steps are skipped, action batches carry fixed
idempotency keys (the server dedups a resend), and receipts are re-read from the journaled
stream position. Steps that spend game money stop at WAITING_APPROVAL until a human passes
--approve for that step. All calls go through control/policy.py first.

  python3 control/mission.py status              # where the mission stands (safe, free)
  python3 control/mission.py run                 # run free steps, stop at the next approval
  python3 control/mission.py run --approve build # ~$352k: insured satellite kit + rocket
  python3 control/mission.py run --approve launch  # ~$95k fuel, then launch on a GO

Twin-transmitter satellite to leo_return (swarm plan #2), as a new mission:
  python3 control/mission.py run --name m2 --design twin --dest leo_return --azimuth 90
  python3 control/mission.py run --name m2 --approve build --approve launch
--design/--dest/--azimuth are journaled on first use and cannot change later in that mission.
The blueprint step registers a design that has no bp-* yet (free).

The step list maps 1:1 onto mission states for the Durable Swarm API (PLANNED -> BUILT ->
FUELED -> LAUNCHED -> DEPLOYED -> EARNING); DURABLE_API_URL / DURABLE_TOKEN are empty in
.env, so the journal is local for now.
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv, _argv = sys.argv[:1], sys.argv   # first_launch must not parse our flags on import
import first_launch as F   # noqa: E402
import policy              # noqa: E402
import designs             # noqa: E402
import conditions          # noqa: E402
sys.argv = _argv
sys.path.insert(0, os.path.join(F.ROOT, "tools"))
import vm_lint             # noqa: E402


def preflight(st):
    v = policy.check_version()
    src = open(os.path.join(F.ROOT, "flight", "ascent.py")).read()
    least = policy.check_flight_program(src, F.SAT_MASS_T, az=F.AZIMUTH, dest=F.DEST)
    bad = vm_lint.lint(open(os.path.join(F.ROOT, "flight", "guardian.py")).read())
    if bad:
        raise policy.PolicyBlock("guardian lint: %s" % bad[:3])
    d = designs.DESIGNS[st["design"]]
    try:
        designs.check(d, F.catalog() or {})
    except ValueError as e:
        raise policy.PolicyBlock("design %s: %s" % (st["design"], e))
    need = mission_usd(d)
    cash = F.latest_pulse().get("cash") or 0
    if cash - need < policy.policy()["min_cash_after_usd"]:
        raise policy.PolicyBlock("cash $%.0f cannot cover ~$%.0fk and keep the $%.0f floor (data/policy.json "
                                 "min_cash_after_usd is the team's call)"
                                 % (cash, need / 1000, policy.policy()["min_cash_after_usd"]))
    return ("design %s (%.1f t), dest %s az %.1f, server %s, sim least fuel %.1f t (after plane change), "
            "guardian lint ok, cash $%.0f, mission ~$%.0fk" % (st["design"], F.SAT_MASS_T, F.DEST, F.AZIMUTH, v,
                                                            least, cash, need / 1000))


ROCKET_USD = 199089 * 1.08
FUEL_USD = 95000.0


def mission_usd(d):
    return designs.build_usd(d) + ROCKET_USD + FUEL_USD


def blueprint(st):
    """Free: register the design's blueprint once (register_blueprint has no cost) and journal its id."""
    d = designs.DESIGNS[st["design"]]
    if d["bp"]:
        st["sat_bp"] = d["bp"]
        return "existing %s (%s)" % (d["bp"], d["name"])
    if not st.get("sat_bp"):
        act = {"kind": "register_blueprint", "name": d["name"], "frame": d["frame"], "modules": d["modules"]}
        s0 = st.get("blueprint_seq") or F.max_seq()
        st["blueprint_seq"] = s0
        F.save_state(st)
        F.post_actions([act], "bnl-register-%s" % d["name"])     # server dedups a rerun
        r = F.first_receipt(s0, [d["name"]], timeout=60)
        if not r.get("ok") or not r.get("created_id"):
            raise SystemExit("register_blueprint %s failed: %s" % (d["name"], r.get("summary") or "no receipt"))
        st["sat_bp"] = r["created_id"]
        F.save_state(st)
    return "registered %s (%s): %s + %s" % (st["sat_bp"], d["name"], d["frame"], d["modules"])


def upload(st):
    F.upload(st)
    return "ascent %s, guardian %s" % (st["program_id"], st["guardian_id"])


def build(st):
    F.build(st)
    return "kit %s, rocket %s" % (st["kit_id"], st["rocket_id"])


def bind_ascent(st):
    F.prep(st)
    return "ascent %s bound to %s" % (st["program_id"], F.ASSEMBLY)


def launch(st):
    if not st.get("launched"):
        F.watch(st, False)      # waits for GO, buys fuel, refuels, launches, deploys, binds
    elif not (st.get("satellite_bound") and st.get("satellite_id")):
        F.deploy(st)            # resumed after orbit: finish protecting the satellite first
    if not st.get("satellite_bound"):
        raise SystemExit("satellite %s has NO caretaker bound" % st.get("satellite_id"))
    return "orbit: %s | satellite %s guarded, stage guarded: %s" % (
        (st.get("launch_receipt") or {}).get("summary"), st["satellite_id"], st.get("stage_bound"))


def monitor(st):
    F.monitor(st, ticks=20)
    v = st.get("last_vitals") or {}
    if not (v.get("beamed_usd") or 0) > 0:
        raise SystemExit("no beamed-power income after 20 ticks: %s" % v)
    return "earning: %s" % v


# name, what it costs, approval needed, function, mission state once done
STEPS = [
    ("preflight", "free", None, preflight, "PLANNED"),
    ("upload", "free", None, upload, "PLANNED"),
    ("blueprint", "free", None, blueprint, "PLANNED"),
    ("build", "~$352-410k", "build", build, "BUILT"),
    ("bind_ascent", "free", None, bind_ascent, "BUILT"),
    ("launch", "~$95k fuel", "launch", launch, "DEPLOYED"),
    ("monitor", "free", None, monitor, "EARNING"),
]


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def configure(name, st):
    F.KEY_SUFFIX, F.KIT = name, "bnl-powersat-%s" % name
    F.ASSEMBLY = st.get("rocket_id") or "unbuilt"
    F.GUARDIAN = st.get("guardian_id")
    d = designs.DESIGNS[st.get("design", "single")]
    F.SAT_MASS_T, F.SAT_BUILD_USD = d["mass_t"], designs.build_usd(d)
    F.SAT_BP = st.get("sat_bp") or d["bp"] or "unregistered"
    if st.get("dest"):
        F.DEST, F.AZIMUTH = st["dest"], st["azimuth"]
    F.GUARD = make_guard(st)


def snapshot_now(st):
    d = designs.DESIGNS[st.get("design", "single")]
    return conditions.snapshot(st.get("dest") or F.DEST, d, mission_usd(d))


def make_guard(st):
    """Rule 6 at the moment of sending: re-read conditions, compare with the approved decision."""
    def guard(actions):
        cur = snapshot_now(st)
        why = policy.check_drift(st.get("decision"), cur)
        kinds = [a["kind"] for a in actions if policy.is_commit(a)]
        F.log("drift_check", ok=not why, actions=kinds, decision=st.get("decision"), now=cur, reasons=why)
        st.setdefault("drift_checks", []).append({"at": now(), "tick": cur["tick"], "actions": kinds,
                                                  "ok": not why, "reasons": why})
        F.save_state(st)
        if why and not st.get("decision"):
            raise policy.PolicyBlock("STOP: %s. Nothing sent." % why[0])
        if why:
            raise policy.PolicyBlock("STOP, conditions changed since the approval at tick %s: %s. Nothing sent. "
                                     "Re-run with --approve to decide again on current conditions."
                                     % (st["decision"].get("tick"), "; ".join(why)))
    return guard


def run(name, st, approve):
    if approve:
        # The human decides on the conditions as they are now; every commit is checked against them.
        st["decision"] = snapshot_now(st)
        st["decision"]["approved"] = list(approve)
        F.log("decision_recorded", **st["decision"])
        print("decision recorded at tick %(tick)s: %(dest)s debris %(debris_t)s t, risk %(risk_pct)s%%, "
              "price $%(price)s, plan EV $%(ev)s" % st["decision"])
    for a in approve:
        st.setdefault("approved", {})[a] = now()
    for step, cost, needs, fn, _ in STEPS:
        j = st.setdefault("steps", {}).setdefault(step, {})
        if j.get("status") == "done":
            continue
        if needs and needs not in st.get("approved", {}):
            j.update(status="waiting_approval", at=now(), detail="needs --approve %s (%s)" % (needs, cost))
            F.save_state(st)
            break
        j.update(status="running", at=now(), detail="")
        F.save_state(st)
        configure(name, st)
        try:
            detail = fn(st)
        except (SystemExit, policy.PolicyBlock, Exception) as e:   # journal it; a rerun resumes here
            j.update(status="failed", at=now(), detail="%s: %s" % (type(e).__name__, e))
            F.save_state(st)
            break
        j.update(status="done", at=now(), detail=detail)
        F.save_state(st)
    show(st)


def show(st):
    state = "PLANNED"
    print("%-12s %-11s %-17s %-19s %s" % ("step", "cost", "status", "at", "detail"))
    for step, cost, _, _, after in STEPS:
        j = (st.get("steps") or {}).get(step, {})
        if j.get("status") == "done":
            state = after
        print("%-12s %-11s %-17s %-19s %s" % (step, cost, j.get("status", "pending"), j.get("at", ""),
                                               j.get("detail", "")))
    sub = {k: st.get(k) for k in ("fuel_bought", "refueled", "launched", "satellite_id", "satellite_bound",
                                  "stage_bound") if k in st}
    if st.get("decision"):
        print("approved decision: %s" % st["decision"])
    for c in (st.get("drift_checks") or [])[-3:]:
        print("drift check tick %s %s: %s" % (c["tick"], "OK" if c["ok"] else "STOPPED", c["reasons"] or c["actions"]))
    print("mission state: %s | approved: %s | launch sub-steps: %s" % (state, list(st.get("approved", {})), sub))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["status", "run"])
    ap.add_argument("--name", default="m1")
    ap.add_argument("--approve", action="append", default=[], choices=["build", "launch"])
    ap.add_argument("--dest", help="destination node (default %s); agents/strategist.py proposes one" % F.DEST)
    ap.add_argument("--azimuth", type=float, help="launch azimuth, inside the corridor (default %s)" % F.AZIMUTH)
    ap.add_argument("--design", choices=sorted(designs.DESIGNS), help="satellite design (default single)")
    a = ap.parse_args()
    F.STATE = os.path.join(F.ROOT, "data", "mission_%s.json" % a.name)
    st = F.load_state()
    # A mission's design and destination are fixed once chosen: a rerun cannot switch them mid-flight.
    for key, val in (("design", a.design), ("dest", a.dest), ("azimuth", a.azimuth)):
        if val is not None and st.get(key) not in (None, val):
            raise SystemExit("mission %s already uses %s=%s; start a new --name to change it" % (a.name, key, st[key]))
        if val is not None:
            st[key] = val
    st.setdefault("design", "single")
    if st.get("dest") and st.get("azimuth") is None:
        raise SystemExit("--dest needs --azimuth")
    configure(a.name, st)
    if a.cmd == "status":
        show(st)
    else:
        run(a.name, st, a.approve)


if __name__ == "__main__":
    main()
