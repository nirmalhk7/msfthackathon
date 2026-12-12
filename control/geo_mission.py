"""GEO mission: self-propelled satellite bp-43979 from Alcantara to geo_ring. Resumable, journaled.

  python3 control/geo_mission.py status
  python3 control/geo_mission.py run            # runs every step it can; rerun resumes

Route (docs/GEO.md): build kit + Starter Lifter at earth_alcantara (SPAXZ public pad) -> fuel ->
launch az 90 to leo_equatorial with the kit and ~14 t hydrolox as cargo -> deploy + bind caretaker ->
refuel the satellite from the delivered cargo -> launch_transit to geo_ring with our own tof_hours.

Every money-committing send goes through first_launch.post_actions -> policy.check_actions and the
GEO guard below (fresh catalog: geo_ring debris, server version, time left, cash floor).
"""
import argparse
import datetime as dt
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv, _argv = sys.argv[:1], sys.argv
import first_launch as F   # noqa: E402
import policy              # noqa: E402
import designs             # noqa: E402
sys.argv = _argv
sys.path.insert(0, os.path.join(F.ROOT, "physics"))
import transfer as T       # noqa: E402

NAME = os.environ.get("GEO_NAME", "geo2")
PAD = "earth_alcantara"
AZ = 90.0
PARK = "leo_equatorial"
DEST = "geo_ring"
DESIGN = designs.DESIGNS["geo"]
ISP = 450.0
MAX_TRANSFER_DV = 5.0          # km/s we accept (capacity check below is the real limit)
# Starter Lifter cargo cap is 13.5 t (server, tick 5066): kit 9.2 t + 4.3 t hydrolox cargo. The rest of the
# satellite's propellant comes from the spent upper stage in orbit (~17 t hydrolox left) by transfer_propellant.
# geo1 (tick 5183-5289) lesson: cargo and stage lh2 boil off within ~50 ticks and leo_equatorial debris
# wears a satellite from 100% to 0% in ~100 ticks. So: no cargo; deploy, fill from the stage and leave
# for GEO within a few ticks of orbit. Stage reached orbit with 18.4 t left at 13.5 t payload.
CARGO = {}
SAT_REFUEL = {}
EXPECTED_STAGE_T = 20.0   # v18.3 stand at 9.2 t payload: 22.14 t left at SECO
LOX_FRAC = 0.857
MIN_TICKS_LEFT = 1600          # GEO payback ~1,570 ticks
MAX_GEO_DEBRIS_T = 2.0
MFG, PROP = 1.15, 1.12         # Alcantara cost multipliers (catalog)
KIT_USD = DESIGN["parts_usd"] * MFG * 1.08
ROCKET_USD = 199089 / 0.93 * MFG * 1.08
STATE = os.path.join(F.ROOT, "data", "mission_%s.json" % NAME)


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def fresh_catalog():
    return T.catalog()


def guard(actions):
    """Send-time re-check for every commit (build, fuel, refuel, launch, transfer)."""
    c = fresh_catalog()
    nodes = {n["id"]: n for n in c["nodes"]}
    why = []
    deb = nodes[DEST]["orbital_debris_t"]
    if deb > MAX_GEO_DEBRIS_T:
        why.append("geo_ring debris %.1f t > %.1f t" % (deb, MAX_GEO_DEBRIS_T))
    left = 10080 - c["tick"]
    if left < MIN_TICKS_LEFT:
        why.append("only %d ticks left (< %d to pay back)" % (left, MIN_TICKS_LEFT))
    policy.check_version()
    kinds = [a["kind"] for a in actions if policy.is_commit(a)]
    F.log("geo_guard", ok=not why, actions=kinds, tick=c["tick"], geo_debris_t=round(deb, 2), reasons=why)
    if why:
        raise policy.PolicyBlock("GEO guard STOP: %s. Nothing sent." % "; ".join(why))


def preflight(st):
    policy.check_version()
    designs.check(DESIGN, F.catalog() or {})
    import exact_sim as X
    fn = X.load_step(open(os.path.join(F.ROOT, "flight", "ascent.py")).read())
    pay = DESIGN["mass_t"] + sum(CARGO.values())
    worst = 1e9
    for shear in (0, 20, 30):
        for td in (0.99, 1.01):
            r = X.Flight(AZ, shear, lat=-2.373, elev=42.0, payload_t=pay, thrust_disp=td, atm_disp=1.0,
                         wind_disp=1).run(fn)
            if r["outcome"] != "success":
                raise policy.PolicyBlock("ascent sim fails at %.1f t, shear %s: %s" % (pay, shear, r.get("outcome")))
            worst = min(worst, r["propellant_remaining_t"])
    if worst < 2.0:
        raise policy.PolicyBlock("ascent margin %.1f t < 2 t at %.1f t payload" % (worst, pay))
    c = fresh_catalog()
    best = T.plan(PARK, DEST, c["tick"] + 1, 8, cat=c)[0]
    need = DESIGN["mass_t"] * (math.exp(best[0] * 1000 / (ISP * 9.80665)) - 1)
    if best[0] > MAX_TRANSFER_DV or need > EXPECTED_STAGE_T:
        raise policy.PolicyBlock("transfer %.2f km/s needs %.1f t > %.1f t expected from stage" % (best[0], need, EXPECTED_STAGE_T))
    cost = KIT_USD + ROCKET_USD + fuel_usd() + 3800
    cash = F.latest_pulse().get("cash") or 0
    if cash - cost < policy.policy()["min_cash_after_usd"]:
        raise policy.PolicyBlock("cash $%.0f - GEO mission ~$%.0fk < floor $%.0f"
                                 % (cash, cost / 1e3, policy.policy()["min_cash_after_usd"]))
    return ("payload %.1f t, ascent least fuel %.1f t; best transfer %.2f km/s (needs %.1f t); cash $%.0f, "
            "mission ~$%.0fk" % (pay, worst, best[0], need, cash, cost / 1e3))


def fuel_usd():
    pr = ((F.catalog() or {}).get("spot_prices_by_hub") or {}).get(PAD) or {}
    total = 0.0
    for k, t in list(F.FUEL.items()) + list(CARGO.items()):
        total += t * pr[k] * 1.10
    return total


def build(st):
    F.build_one(st, "kit", {"kind": "build_assembly", "blueprint_id": DESIGN["bp"], "node_id": PAD,
                            "label": "bnl-geo-kit-%s" % NAME, "packed": True, "insured": True}, KIT_USD)
    F.build_one(st, "rocket", {"kind": "build_assembly", "blueprint_id": F.ROCKET_BP, "node_id": PAD,
                               "label": "bnl-lifter-%s" % NAME, "insured": True}, ROCKET_USD)
    return "kit %s, rocket %s" % (st["kit_id"], st["rocket_id"])


def bind_ascent(st):
    F.ASSEMBLY = st["rocket_id"]
    F.prep(st)
    return "ascent %s bound to %s" % (st.get("program_id"), st["rocket_id"])


def fuel(st):
    if not st.get("fuel_bought"):
        cost = fuel_usd()
        policy.check_spend(cost, "fuel", F.latest_pulse().get("cash"))
        s0 = F.max_seq()
        acts = [{"kind": "spot_trade", "node_id": PAD, "commodity": k, "delta_tonnes": round(t, 2)}
                for k, t in {"lox": F.FUEL["lox"] + CARGO.get("lox", 0), "lch4": F.FUEL["lch4"],
                             "lh2": F.FUEL["lh2"] + CARGO.get("lh2", 0)}.items()]
        F.post_actions(acts, "bnl-geo-fuel-%s" % NAME)
        F.wait_receipts(s0, [[k] for k in ("lox", "lch4", "lh2")])
        st["fuel_bought"] = True
        F.save_state(st)
    if not st.get("refueled"):
        s0 = F.max_seq()
        act = {"kind": "refuel_assembly", "assembly_id": st["rocket_id"]}
        act.update({k + "_tonnes": t for k, t in F.TANK.items()})
        F.post_actions([act], "bnl-geo-refuel-%s" % NAME)
        F.wait_receipts(s0, [["refuel"]])
        st["refueled"] = True
        F.save_state(st)
    return "fuel bought and loaded"


def launch(st):
    if not st.get("launched"):
        for attempt in range(40):
            s0 = F.max_seq()
            act = {"kind": "launch_transit", "assembly_id": st["rocket_id"], "destination_node": PARK,
                   "launch_azimuth_deg": AZ, "kits": [st["kit_id"]]}
            if CARGO:
                act["cargo"] = CARGO
            F.post_actions([act], "bnl-geo-launch-%s-%d" % (NAME, s0))
            r = F.first_receipt(s0, ["orbit", "scrub", "hold", "weather", "launch", "pad", "capacity", st["rocket_id"]], timeout=60)
            st.setdefault("launch_tries", []).append({"at": now(), "summary": r.get("summary"), "ok": r.get("ok")})
            F.save_state(st)
            s = (r.get("summary") or "").lower()
            if r.get("ok") and "orbit" in s:
                st["launched"], st["launch_receipt"] = True, r
                F.save_state(st)
                break
            if any(w in s for w in ("scrub", "weather", "hold")):
                time.sleep(5)
                continue
            raise SystemExit("launch failed: %s" % (r.get("summary") or "no receipt"))
        else:
            raise SystemExit("launch held by weather for 40 tries")
    return "orbit: %s" % (st["launch_receipt"].get("summary") or "")[:160]


def pulse_asm(aid):
    return next((a for a in F.latest_pulse().get("assemblies") or [] if a["assembly_id"] == aid), {})


def deploy_fast(st):
    """Unpack the kit, retrying every tick (the first try right after orbit can say 'unknown kit')."""
    if not st.get("satellite_id"):
        for n in range(12):
            s0 = F.max_seq()
            F.post_actions([{"kind": "deploy_kit", "kit_id": st["kit_id"], "label": "bnl-geo-sat-%s" % NAME}],
                           "bnl-geo-deploy-%s-%d" % (NAME, s0))
            r = F.first_receipt(s0, ["kit", "deploy", "unpack", st["kit_id"]], timeout=10)
            if r.get("ok") and r.get("created_id"):
                st["satellite_id"] = r["created_id"]
                F.save_state(st)
                break
            time.sleep(1.0)
        else:
            raise SystemExit("deploy_kit kept failing: %s" % r.get("summary"))
    if not st.get("satellite_bound"):
        st["satellite_bound"] = F.bind_guardian(st["satellite_id"], "sat%s" % NAME, tries=3)
        F.save_state(st)
    return "satellite %s, caretaker bound %s" % (st["satellite_id"], st["satellite_bound"])


def refuel_sat(st):
    if not st.get("sat_refueled"):
        want = dict(st.get("sat_refuel_want") or SAT_REFUEL)
        for n in range(4):   # cargo boils off in orbit: shrink to what the node holds
            s0 = F.max_seq()
            act = dict({"kind": "refuel_assembly", "assembly_id": st["satellite_id"]}, **want)
            F.post_actions([act], "bnl-geo-satfuel-%s-%d" % (NAME, s0))
            r = F.first_receipt(s0, ["refuel", "insufficient", st["satellite_id"]], timeout=40)
            s = r.get("summary") or ""
            if r.get("ok") or "insufficient" not in s:
                break
            com = s.split()[1]          # "insufficient lox at 'leo_equatorial': need 3.60t, have 3.43t"
            have = float(s.rsplit("have", 1)[1].strip().rstrip("t"))
            want[com + "_tonnes"] = max(0.0, round(have - 0.02, 2))
            st["sat_refuel_want"] = want
            F.save_state(st)
        if not r.get("ok"):
            raise SystemExit("satellite refuel failed: %s" % r.get("summary"))
        SAT_REFUEL.update(want)
        st["sat_refueled"], st["sat_refuel_receipt"] = True, r.get("summary")
        F.save_state(st)
    return st["sat_refuel_receipt"]


def stage_fuel(st):
    """Move as much hydrolox as the stage will give, at 85.7/14.3, searching down from its full load."""
    if not st.get("stage_fuel_moved"):
        moved = 0.0
        tot = min(32.0, (pulse_asm(st["rocket_id"]).get("fuel_t") or 0.0) - 0.1)
        while tot > 0.5:
            s0 = F.max_seq()
            act = {"kind": "transfer_propellant", "from_assembly_id": st["rocket_id"], "to_assembly_id": st["satellite_id"],
                   "lox_tonnes": round(tot * LOX_FRAC, 2), "lh2_tonnes": round(tot * (1 - LOX_FRAC), 2)}
            F.post_actions([act], "bnl-geo-stagefuel-%s-%d" % (NAME, s0))
            r = F.first_receipt(s0, ["transfer", "propellant", "insufficient", st["satellite_id"], st["rocket_id"]], timeout=10)
            F.log("stage_fuel_try", tonnes=round(tot, 2), ok=r.get("ok"), summary=r.get("summary"))
            if r.get("ok"):
                moved += tot
                if moved > 12.0:
                    break
                tot = tot / 2          # one more top-up from whatever is left
                continue
            tot -= 1.0 if tot > 6 else 0.5
        st["stage_fuel_moved"] = round(moved, 2)
        st["sat_fuel_t"] = pulse_asm(st["satellite_id"]).get("fuel_t")
        F.save_state(st)
        if moved < 0.5:
            raise SystemExit("stage gave no propellant")
    return "moved %.1f t from stage (satellite shows %s t)" % (st["stage_fuel_moved"], st.get("sat_fuel_t"))


def _old_stage_fuel(st):
    if not st.get("stage_fuel_moved"):
        c = fresh_catalog()
        dv = T.plan(PARK, DEST, c["tick"] + 1, 6, cat=c)[0][0]
        need = DESIGN["mass_t"] * (math.exp(min(dv, MAX_TRANSFER_DV) * 1000 / (ISP * 9.80665)) - 1) + 0.6
        have = sum(SAT_REFUEL.values())
        stage = next((a for a in F.latest_pulse().get("assemblies") or [] if a["assembly_id"] == st["rocket_id"]), {})
        avail = (stage.get("fuel_t") or 0.0) - 0.3
        move = max(0.0, min(need - have, avail, 32.0 - have))
        if move < need - have - 0.05:
            st["stage_fuel_note"] = "stage has %.1f t; satellite will hold %.1f t of %.1f t needed" % (avail, have + move, need)
        s0 = F.max_seq()
        act = {"kind": "transfer_propellant", "from_assembly_id": st["rocket_id"], "to_assembly_id": st["satellite_id"],
               "lox_tonnes": round(move * LOX_FRAC, 2), "lh2_tonnes": round(move * (1 - LOX_FRAC), 2)}
        F.post_actions([act], "bnl-geo-stagefuel-%s" % NAME)
        r = F.first_receipt(s0, ["transfer", "propellant", st["satellite_id"], st["rocket_id"]], timeout=40)
        st["stage_fuel_receipt"] = r.get("summary")
        F.save_state(st)
        if not r.get("ok"):
            raise SystemExit("transfer_propellant failed: %s" % r.get("summary"))
        st["stage_fuel_moved"] = round(move, 2)
        F.save_state(st)
    return "moved %s t from stage: %s %s" % (st["stage_fuel_moved"], st.get("stage_fuel_receipt"), st.get("stage_fuel_note", ""))


def transfer(st):
    if not st.get("transferred"):
        c = fresh_catalog()
        plans = T.plan(PARK, DEST, c["tick"] + 1, 10, cat=c)
        dv, k, tof, dep, cap = plans[0]
        loaded = pulse_asm(st["satellite_id"]).get("fuel_t") or st.get("stage_fuel_moved") or 0.0
        cap_dv = ISP * 9.80665 * math.log((DESIGN["mass_t"] + loaded) / DESIGN["mass_t"]) / 1000 - 0.05
        plans = [p for p in plans if p[0] <= min(cap_dv, MAX_TRANSFER_DV)] or plans
        dv, k, tof, dep, cap = plans[0]
        if dv > min(cap_dv, MAX_TRANSFER_DV):
            raise SystemExit("best transfer in 6 ticks is %.2f km/s > %.2f; rerun later" % (dv, MAX_TRANSFER_DV))
        while F.latest_pulse()["_tick"] < k - 1:      # send so it executes on the planned tick
            time.sleep(0.5)
        s0 = F.max_seq()
        act = {"kind": "launch_transit", "assembly_id": st["satellite_id"], "destination_node": DEST,
               "tof_hours": tof}
        F.post_actions([act], "bnl-geo-transfer-%s-%d" % (NAME, k))
        r = F.first_receipt(s0, ["transit", DEST, "depart", "burn", "insufficient", "delta", st["satellite_id"]], timeout=60)
        st["transfer_plan"] = {"tick": k, "tof_hours": tof, "dv_km_s": round(dv, 3)}
        st["transfer_receipt"] = r
        F.save_state(st)
        if not r.get("ok"):
            raise SystemExit("transfer failed: %s" % r.get("summary"))
        st["transferred"] = True
        F.save_state(st)
    return "transfer %s: %s" % (st["transfer_plan"], (st["transfer_receipt"] or {}).get("summary"))


STEPS = [("preflight", preflight), ("build", build), ("bind_ascent", bind_ascent), ("fuel", fuel),
         ("launch", launch), ("deploy", deploy_fast), ("stage_fuel", stage_fuel), ("transfer", transfer)]


def configure(st):
    a1 = json.load(open(os.path.join(F.ROOT, "data", "mission_auto1.json")))   # programs uploaded by auto1
    st.setdefault("program_id", a1.get("program_id"))
    st.setdefault("guardian_id", a1.get("guardian_id"))
    F.GUARDIAN = st["guardian_id"]
    F.KEY_SUFFIX, F.KIT = NAME, "bnl-geo-kit-%s" % NAME
    F.SAT_BP, F.SAT_MASS_T = DESIGN["bp"], DESIGN["mass_t"]
    F.DEST, F.AZIMUTH = PARK, AZ
    F.ASSEMBLY = st.get("rocket_id") or "unbuilt"
    F.GUARD = guard


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["status", "run"])
    a = ap.parse_args()
    F.STATE = STATE
    st = F.load_state()
    configure(st)
    if a.cmd == "run":
        for name, fn in STEPS:
            j = st.setdefault("steps", {}).setdefault(name, {})
            if j.get("status") == "done":
                continue
            j.update(status="running", at=now())
            F.save_state(st)
            configure(st)
            try:
                j.update(status="done", at=now(), detail=fn(st))
            except (SystemExit, policy.PolicyBlock, Exception) as e:
                j.update(status="failed", at=now(), detail="%s: %s" % (type(e).__name__, e))
                F.save_state(st)
                print("%-12s FAILED %s" % (name, j["detail"]))
                break
            F.save_state(st)
            print("%-12s done   %s" % (name, j["detail"]))
    for name, _ in STEPS:
        j = (st.get("steps") or {}).get(name, {})
        print("%-12s %-8s %s" % (name, j.get("status", "pending"), (j.get("detail") or "")[:200]))


if __name__ == "__main__":
    main()
