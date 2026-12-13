"""Hold GEO power kits until debris is low, then redeploy and keep them repaired.

Phases (loops until the match ends):
  WAIT    kits packed; check geo_ring debris every 30 s (free catalog GET).
  DEPLOY  debris < DEPLOY_BELOW_T: deploy every held kit, bind the guardian.
  RUN     repair (repack + redeploy) any satellite under HEAL_BELOW health.
          If debris climbs above REPACK_ABOVE_T, pack every satellite still
          >= 50% health and go back to WAIT.

Held kits live in data/geo_held_kits.json as [[label, kit_id], ...].
No cash is spent by any action here.
Run: .venv/bin/python -u agents/geo_redeploy.py   (logs to data/geo_redeploy.log)
"""
import json, os, re, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "control"))
sys.path.insert(0, os.path.join(ROOT, "physics"))
sys.argv = sys.argv[:1]
import first_launch as F  # noqa: E402
import transfer as T  # noqa: E402

NODE = "geo_ring"
PREFIX = "bnl-geo-power"
GUARDIAN = "edge-43049"
DEPLOY_BELOW_T = float(os.environ.get("DEPLOY_BELOW_T", "50"))
REPACK_ABOVE_T = float(os.environ.get("REPACK_ABOVE_T", "120"))
HEAL_BELOW = float(os.environ.get("HEAL_BELOW", "0.70"))
FLOOR = 0.52            # repack refused under 0.50
END_TICK = 10080
HELD = os.path.join(ROOT, "data", "geo_held_kits.json")
LOG = os.path.join(ROOT, "data", "geo_redeploy.log")


def log(event, **kw):
    line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **kw})
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def act(action, match, key):
    s = F.max_seq()
    F.post_actions([action], "bnl-redeploy-%s-%d" % (key, s))
    return F.first_receipt(s, match, timeout=20) or {}


def debris():
    c = T.catalog()
    return c["tick"], {n["id"]: n for n in c["nodes"]}[NODE]["orbital_debris_t"]


def sats():
    return [a for a in F.latest_pulse()["assemblies"]
            if a.get("node_id") == NODE and (a.get("label") or "").startswith(PREFIX)]


def load_held():
    return json.load(open(HELD)) if os.path.exists(HELD) else []


def save_held(held):
    json.dump(held, open(HELD, "w"), indent=1)


def deploy(label, kit):
    for _ in range(10):
        r = act({"kind": "deploy_kit", "kit_id": kit, "label": label}, ["deploy", kit], "deploy-" + kit)
        if r.get("ok"):
            new = re.search(r"asm-\d+", r.get("summary") or "").group(0)
            b = act({"kind": "bind_site_autonomy", "assembly_id": new, "program_id": GUARDIAN}, ["bind", new], "bind-" + new)
            return new, bool(b.get("ok"))
        time.sleep(3)
    log("deploy_failed", kit=kit, label=label, detail=r.get("summary"))
    return None, False


def pack(a):
    r = act({"kind": "repack_assembly", "assembly_id": a["assembly_id"]}, ["repack", a["assembly_id"]], "repack-" + a["assembly_id"])
    if not r.get("ok"):
        log("repack_refused", sat=a["assembly_id"], health=a.get("health"), detail=r.get("summary"))
        return None
    return re.search(r"kit-\d+", r.get("summary") or "").group(0)


def main():
    log("geo_redeploy_start", deploy_below_t=DEPLOY_BELOW_T, repack_above_t=REPACK_ABOVE_T,
        heal_below=HEAL_BELOW, held=load_held())
    phase = "RUN" if sats() and not load_held() else "WAIT"
    last_report = None
    while True:
        try:
            phase, last_report, done = step(phase, last_report)
        except Exception as e:                       # network blips must not kill the watcher
            log("error_retrying", error="%s: %s" % (type(e).__name__, str(e)[:160]))
            time.sleep(20)
            continue
        if done:
            return


def step(phase, last_report):
    """One pass of the WAIT / RUN loop. Returns (phase, last_report, done)."""
    if True:
        tick, deb = debris()
        if tick >= END_TICK:
            log("geo_redeploy_stop", reason="match over")
            return phase, last_report, True
        if phase == "WAIT":
            band = int(deb // 25)
            if band != last_report:
                log("waiting", tick=tick, geo_debris_t=round(deb, 1), held=len(load_held()))
                last_report = band
            if deb < DEPLOY_BELOW_T and load_held():
                held, kept = load_held(), []
                for label, kit in held:
                    new, bound = deploy(label, kit)
                    if new:
                        log("deployed", label=label, kit=kit, new=new, guardian=bound, geo_debris_t=round(deb, 1))
                    else:
                        kept.append([label, kit])
                save_held(kept)
                phase = "RUN"
            time.sleep(30)
            return phase, last_report, False
        # RUN: keep deployed satellites healthy, retreat if debris spikes
        if deb > REPACK_ABOVE_T:
            held = load_held()
            for a in sorted(sats(), key=lambda a: -(a.get("health") or 0)):
                if (a.get("health") or 0) >= FLOOR:
                    kit = pack(a)
                    if kit:
                        held.append([a.get("label"), kit])
                        save_held(held)
            log("repacked_for_debris", tick=tick, geo_debris_t=round(deb, 1), held=len(held))
            return "WAIT", None, False
        for a in sorted(sats(), key=lambda a: a.get("health") or 0):
            h = a.get("health") or 0
            if FLOOR <= h < HEAL_BELOW:
                kit = pack(a)
                if kit:
                    new, bound = deploy(a.get("label"), kit)
                    if not new:                      # keep tracking it; WAIT/DEPLOY retries
                        save_held(load_held() + [[a.get("label"), kit]])
                    log("healed", label=a.get("label"), old=a["assembly_id"], new=new, health_before=h, guardian=bound)
        time.sleep(5)
        return phase, last_report, False


if __name__ == "__main__":
    main()
