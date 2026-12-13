"""Heavy GEO mission: the recipe that worked three times (teammate, ticks 5547-5684).

  GEO_NAME=geo4 python3 control/geo_heavy.py run      # resumable; rerun continues from the journal
  GEO_NAME=geo4 python3 control/geo_heavy.py status

bnl-heavy-geo (bp-46028, 970 t) carries the packed bnl-geo-lite kit (bp-46029, 7.8 t) to leo_equatorial,
then the same stage flies on to geo_ring (~3.9 km/s, ~58 t cruise propellant), the kit is unpacked there,
the caretaker is bound, and the spent stage is scrapped so it cannot drift into the satellites.
Financed with Venture Credit when cash is short. Every commit passes policy.check_actions + the GEO guard.
"""
import argparse
import datetime as dt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv, _argv = sys.argv[:1], sys.argv
import first_launch as F   # noqa: E402
import policy              # noqa: E402
sys.argv = _argv
sys.path.insert(0, os.path.join(F.ROOT, "physics"))
import transfer as T       # noqa: E402

NAME = os.environ.get("GEO_NAME", "geo4")
PICKUP_KIT = os.environ.get("PICKUP_KIT")   # a kit already stowed in leo_equatorial: no new kit is built
PAD, AZ, PARK, DEST = "earth_alcantara", 90.0, "leo_equatorial", "geo_ring"
ROCKET_BP, KIT_BP = "bp-46028", "bp-46029"
ASCENT, GUARDIAN = "gnc-46181", "edge-43049"
KIT_USD, ROCKET_USD = 127650 * 1.08, 457252 * 1.08          # insured
BUYS = [("lox", 500.0), ("lox", 293.0), ("lch4", 144.5), ("lh2", 49.0)]
TANK = {"lox_tonnes": 781.2, "lh2_tonnes": 45.7, "lch4_tonnes": 143.0}
CASH_BUFFER = 80000.0
CREDIT_LINE = 2500000.0
MAX_GEO_DEBRIS_T, MIN_TICKS_LEFT = 2.0, 1200
STATE = os.path.join(F.ROOT, "data", "mission_%s.json" % NAME)


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def pulse():
    return F.latest_pulse()


def asm(aid):
    return next((a for a in pulse().get("assemblies") or [] if a["assembly_id"] == aid), {})


def guard(actions):
    c = T.catalog()
    deb = {n["id"]: n for n in c["nodes"]}[DEST]["orbital_debris_t"]
    why = []
    if deb > MAX_GEO_DEBRIS_T:
        why.append("geo_ring debris %.1f t > %.1f t" % (deb, MAX_GEO_DEBRIS_T))
    if 10080 - c["tick"] < MIN_TICKS_LEFT:
        why.append("only %d ticks left" % (10080 - c["tick"]))
    F.log("geo_guard", mission=NAME, ok=not why, actions=[a["kind"] for a in actions if policy.is_commit(a)],
          tick=c["tick"], geo_debris_t=round(deb, 2), reasons=why)
    if why:
        raise policy.PolicyBlock("GEO guard STOP: %s. Nothing sent." % "; ".join(why))


def send(acts, tag, words, timeout=40):
    s0 = F.max_seq()
    F.post_actions(acts, "bnl-%s-%s-%d" % (NAME, tag, s0))
    return F.first_receipt(s0, words, timeout=timeout)


def kit_usd():
    return 0.0 if PICKUP_KIT else KIT_USD


def fuel_quote():
    pr = ((F.catalog() or {}).get("spot_prices_by_hub") or {}).get(PAD) or {}
    return sum(t * pr[k] * 1.25 for k, t in BUYS)     # buying moves the AMM: lox 268 -> 382 over three missions


def finance(st):
    need = kit_usd() + ROCKET_USD + fuel_quote() + 4000 + CASH_BUFFER
    cash = pulse().get("cash") or 0.0
    st["quote_usd"] = round(need)
    if cash < need and not st.get("credit_drawn"):
        room = CREDIT_LINE - (pulse().get("credit_debt") or 0.0) - 5000.0
        amt = float(int((need - cash) / 10000 + 1) * 10000)
        if amt > room:
            raise SystemExit("NOFUNDS need $%.0fk, cash $%.0fk, credit room $%.0fk" % (need / 1e3, cash / 1e3, room / 1e3))
        r = send([{"kind": "draw_credit", "amount": amt}], "credit", ["credit", "draw"])
        if not r.get("ok"):
            raise SystemExit("draw_credit %.0f refused: %s" % (amt, r.get("summary")))
        st["credit_drawn"] = amt
        F.save_state(st)
        time.sleep(3)
    return "need ~$%.0fk, cash $%.0fk, drew $%.0fk" % (need / 1e3, (pulse().get("cash") or 0) / 1e3,
                                                     (st.get("credit_drawn") or 0) / 1e3)


def build(st):
    if PICKUP_KIT:
        st["kit_id"] = PICKUP_KIT
        F.save_state(st)
    F.build_one(st, "kit", {"kind": "build_assembly", "blueprint_id": KIT_BP, "node_id": PAD,
                            "label": "bnl-geo-lite-kit-%s" % NAME, "packed": True, "insured": True}, KIT_USD)
    F.build_one(st, "rocket", {"kind": "build_assembly", "blueprint_id": ROCKET_BP, "node_id": PAD,
                               "label": "bnl-heavy-%s" % NAME, "insured": True}, ROCKET_USD)
    return "kit %s, rocket %s" % (st["kit_id"], st["rocket_id"])


def fuel(st):
    if not st.get("fuel_bought"):
        q = fuel_quote()
        policy.check_spend(q, "fuel", pulse().get("cash"))
        s0 = F.max_seq()
        F.post_actions([{"kind": "spot_trade", "node_id": PAD, "commodity": k, "delta_tonnes": t} for k, t in BUYS],
                       "bnl-%s-fuel" % NAME)
        F.wait_receipts(s0, [["lox"], ["lox"], ["lch4"], ["lh2"]])
        st["fuel_bought"] = True
        F.save_state(st)
    if not st.get("refueled"):
        r = send([dict({"kind": "refuel_assembly", "assembly_id": st["rocket_id"]}, **TANK)], "refuel", ["refuel"])
        if not r.get("ok"):
            raise SystemExit("refuel failed: %s" % r.get("summary"))
        st["refueled"] = True
        F.save_state(st)
    if not st.get("bound"):
        r = send([{"kind": "bind_flight_software", "assembly_id": st["rocket_id"], "phase": "ascent",
                   "program_id": ASCENT}], "bind", ["bound", "bind"])
        if not r.get("ok"):
            raise SystemExit("bind failed: %s" % r.get("summary"))
        st["bound"] = True
        F.save_state(st)
    return "fuelled %.1f t, %s bound" % (asm(st["rocket_id"]).get("fuel_t") or 0, ASCENT)


def launch(st):
    if not st.get("launched"):
        for n in range(60):
            r = send([{"kind": "launch_transit", "assembly_id": st["rocket_id"], "destination_node": PARK,
                       "launch_azimuth_deg": AZ, "kits": [] if PICKUP_KIT else [st["kit_id"]]}], "launch",
                     ["orbit", "scrub", "hold", "weather", "pad", "capacity", "launch", st["rocket_id"]], timeout=60)
            s = (r.get("summary") or "").lower()
            st.setdefault("launch_tries", []).append({"at": now(), "summary": r.get("summary")})
            F.save_state(st)
            if r.get("ok") and "orbit" in s:
                st["launched"], st["launch_receipt"] = True, r.get("summary")
                F.save_state(st)
                break
            if any(w in s for w in ("scrub", "weather", "hold")):
                time.sleep(5)
                continue
            raise SystemExit("launch failed: %s" % (r.get("summary") or "no receipt"))
        else:
            raise SystemExit("held by weather for 60 tries")
    return st["launch_receipt"][:170]


def to_geo(st):
    """Fly the stage (kit still stowed) to geo_ring at the cheapest window in the next 3 ticks."""
    if not st.get("transferred"):
        for n in range(8):
            c = T.catalog()
            if n < 2:   # teammate's three flights: 3857 m/s every time = Hohmann, ETA next tick
                nodes = {x["id"]: x["orbital_elements"] for x in c["nodes"] if x.get("orbital_elements")}
                ea, eb = nodes[PARK], nodes[DEST]
                dv, tof = T.hohmann_dv(ea["a"], eb["a"], abs(ea["inc_deg"] - eb["inc_deg"]))
                k = c["tick"] + 1
                act = {"kind": "launch_transit", "assembly_id": st["rocket_id"], "destination_node": DEST,
                       "transfer_mode": "hohmann", "tof_hours": round(tof, 3), "kits": [st["kit_id"]]}
            else:
                dv, k, tof, dep, cap = T.plan(PARK, DEST, c["tick"] + 1, 3, cat=c)[0]
                while pulse()["_tick"] < k - 1:
                    time.sleep(0.4)
                act = {"kind": "launch_transit", "assembly_id": st["rocket_id"], "destination_node": DEST,
                       "tof_hours": round(tof, 3), "kits": [st["kit_id"]]}
            r = send([act], "togeo%d" % n, ["lambert", "depart", "transit", DEST, "insufficient", st["rocket_id"]],
                     timeout=30)
            st.setdefault("geo_tries", []).append({"tick": k, "dv": round(dv, 3), "tof": tof, "summary": r.get("summary")})
            F.save_state(st)
            if r.get("ok") and "payload 0.0t" in (r.get("summary") or ""):
                raise SystemExit("departed WITHOUT the kit: %s" % r.get("summary"))
            if r.get("ok"):
                st["transferred"], st["transfer_receipt"] = True, r.get("summary")
                F.save_state(st)
                break
            time.sleep(1)
        else:
            raise SystemExit("GEO departure refused 8 times: %s" % st["geo_tries"][-1])
    for n in range(40):                      # arrival is the next tick
        a = asm(st["rocket_id"])
        if a.get("node_id") == DEST and not a.get("in_transit"):
            break
        time.sleep(1)
    return st["transfer_receipt"][:170]


def deploy(st):
    if not st.get("satellite_id"):
        for n in range(15):
            r = send([{"kind": "deploy_kit", "kit_id": st["kit_id"], "label": "bnl-geo-power-%s" % NAME}],
                     "deploy%d" % n, ["kit", "deploy", st["kit_id"]], timeout=10)
            if r.get("ok") and r.get("created_id"):
                st["satellite_id"] = r["created_id"]
                F.save_state(st)
                break
            time.sleep(1)
        else:
            raise SystemExit("deploy_kit kept failing: %s" % r.get("summary"))
    if not st.get("satellite_bound"):
        for n in range(6):
            r = send([{"kind": "bind_site_autonomy", "assembly_id": st["satellite_id"], "program_id": GUARDIAN}],
                     "guard%d" % n, [st["satellite_id"], "autonomy", "unknown"], timeout=10)
            if r.get("ok"):
                st["satellite_bound"] = True
                F.save_state(st)
                break
            time.sleep(1.5)
    where = asm(st["satellite_id"]).get("node_id")
    if where != DEST:
        raise SystemExit("satellite %s is at %s, not %s: stage kept" % (st["satellite_id"], where, DEST))
    if not st.get("stage_scrapped"):
        r = send([{"kind": "scrap_assembly", "assembly_id": st["rocket_id"]}], "scrap", ["scrap", st["rocket_id"]], 20)
        st["stage_scrapped"] = bool(r.get("ok"))
        F.save_state(st)
    return "satellite %s at %s, caretaker bound %s, stage scrapped %s" % (
        st["satellite_id"], DEST, st.get("satellite_bound"), st.get("stage_scrapped"))


STEPS = [("finance", finance), ("build", build), ("fuel", fuel), ("launch", launch),
         ("to_geo", to_geo), ("deploy", deploy)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["status", "run"])
    a = ap.parse_args()
    F.STATE = STATE
    st = F.load_state()
    F.KEY_SUFFIX, F.GUARD = NAME, guard
    policy.check_version()
    if a.cmd == "run":
        for name, fn in STEPS:
            j = st.setdefault("steps", {}).setdefault(name, {})
            if j.get("status") == "done":
                continue
            j.update(status="running", at=now())
            F.save_state(st)
            try:
                j.update(status="done", at=now(), detail=fn(st))
            except (SystemExit, policy.PolicyBlock, Exception) as e:
                j.update(status="failed", at=now(), detail="%s: %s" % (type(e).__name__, e))
                F.save_state(st)
                print("%-8s %-8s FAILED %s" % (NAME, name, j["detail"]), flush=True)
                break
            F.save_state(st)
            print("%-8s %-8s done   %s" % (NAME, name, j["detail"]), flush=True)
    for name, _ in STEPS:
        j = (st.get("steps") or {}).get(name, {})
        print("%-8s %-8s %-8s %s" % (NAME, name, j.get("status", "pending"), (j.get("detail") or "")[:200]))


if __name__ == "__main__":
    main()
