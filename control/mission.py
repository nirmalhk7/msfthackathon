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
sys.argv = _argv
sys.path.insert(0, os.path.join(F.ROOT, "tools"))
import vm_lint             # noqa: E402


def preflight(st):
    v = policy.check_version()
    src = open(os.path.join(F.ROOT, "flight", "ascent.py")).read()
    least = policy.check_flight_program(src, F.SAT_MASS_T)
    bad = vm_lint.lint(open(os.path.join(F.ROOT, "flight", "guardian.py")).read())
    if bad:
        raise policy.PolicyBlock("guardian lint: %s" % bad[:3])
    cash = F.latest_pulse().get("cash") or 0
    if cash - 450000 < policy.policy()["min_cash_after_usd"]:
        raise policy.PolicyBlock("cash $%.0f cannot cover ~$450k and keep the floor" % cash)
    return "server %s, sim least fuel %.1f t with %.1f t payload, guardian lint ok, cash $%.0f" % (
        v, least, F.SAT_MASS_T, cash)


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
    ("build", "~$352k", "build", build, "BUILT"),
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


def run(name, st, approve):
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
    print("mission state: %s | approved: %s | launch sub-steps: %s" % (state, list(st.get("approved", {})), sub))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["status", "run"])
    ap.add_argument("--name", default="m1")
    ap.add_argument("--approve", action="append", default=[], choices=["build", "launch"])
    a = ap.parse_args()
    F.STATE = os.path.join(F.ROOT, "data", "mission_%s.json" % a.name)
    st = F.load_state()
    if a.cmd == "status":
        show(st)
    else:
        run(a.name, st, a.approve)


if __name__ == "__main__":
    main()
