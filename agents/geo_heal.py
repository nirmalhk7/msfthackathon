"""Keep GEO power satellites healthy for free: repack a worn satellite into a kit and
deploy it again at the same node. The redeployed satellite comes back at ~100% health
(seen live: 81% -> 99% at tick 6290). Then rebind the guardian program.

No cash is spent. Repack is refused under 50% health, so act well above that.
Run: .venv/bin/python -u agents/geo_heal.py   (logs to data/geo_heal.log)
"""
import json, os, re, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "control"))
sys.argv = sys.argv[:1]
import first_launch as F  # noqa: E402

NODE = "geo_ring"
PREFIX = "bnl-geo-power"
GUARDIAN = "edge-43049"
HEAL_BELOW = float(os.environ.get("HEAL_BELOW", "0.85"))
FLOOR = 0.52            # repack refused under 0.50
END_TICK = 10080
LOG = os.path.join(ROOT, "data", "geo_heal.log")


def log(event, **kw):
    line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **kw})
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def act(action, match, key):
    s = F.max_seq()
    F.post_actions([action], "bnl-heal-%s-%d" % (key, s))
    return F.first_receipt(s, match, timeout=20) or {}


def heal(a):
    aid, label = a["assembly_id"], a.get("label")
    r = act({"kind": "repack_assembly", "assembly_id": aid}, ["repack", aid], "repack-" + aid)
    if not r.get("ok"):
        log("repack_refused", sat=aid, health=a.get("health"), detail=r.get("summary"))
        return
    kit = re.search(r"kit-\d+", r.get("summary") or "").group(0)
    for _ in range(10):
        r = act({"kind": "deploy_kit", "kit_id": kit, "label": label}, ["deploy", kit], "deploy-" + kit)
        if r.get("ok"):
            break
        time.sleep(3)
    else:
        log("deploy_failed", kit=kit, label=label, detail=r.get("summary"))
        return
    new = re.search(r"asm-\d+", r.get("summary") or "").group(0)
    b = act({"kind": "bind_site_autonomy", "assembly_id": new, "program_id": GUARDIAN}, ["bind", new], "bind-" + new)
    log("healed", label=label, old=aid, new=new, health_before=a.get("health"), guardian=bool(b.get("ok")))


def main():
    log("geo_heal_start", heal_below=HEAL_BELOW)
    while True:
        p = F.latest_pulse()
        if p.get("tick", 0) >= END_TICK:
            log("geo_heal_stop", reason="match over")
            return
        worn = sorted((a for a in p["assemblies"]
                       if a.get("node_id") == NODE and (a.get("label") or "").startswith(PREFIX)
                       and FLOOR <= (a.get("health") or 0) < HEAL_BELOW),
                      key=lambda a: a.get("health") or 0)
        for a in worn:
            heal(a)
        time.sleep(5)


if __name__ == "__main__":
    main()
