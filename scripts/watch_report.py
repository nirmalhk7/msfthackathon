"""Chat watcher: follows data/autopilot.log and data/first_launch.log and prints one short line
per thing worth knowing (GO/HOLD changes, mission steps, sends, drift stops, failures), plus a
heartbeat every 5 min and an alarm if the autopilot goes silent. Read-only.
  python3 -u scripts/watch_report.py
"""
import json
import os
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = {"ap": os.path.join(ROOT, "data", "autopilot.log"), "fl": os.path.join(ROOT, "data", "first_launch.log")}
LOUD_FL = {"drift_check", "decision_recorded", "LAUNCH", "enqueue_failed", "receipt_failed", "fuel_check",
           "launch_receipt", "deployed", "bound", "orbit", "HOLD_FUELED"}


def say(msg):
    print("%s %s" % (time.strftime("%H:%M"), msg), flush=True)


def follow():
    pos = {k: (os.path.getsize(p) if os.path.exists(p) else 0) for k, p in FILES.items()}
    while True:
        for k, p in FILES.items():
            if not os.path.exists(p):
                continue
            with open(p) as f:
                f.seek(pos[k])
                for line in f:
                    try:
                        yield k, json.loads(line)
                    except ValueError:
                        pass
                pos[k] = f.tell()
        yield None, None
        time.sleep(1)


last_go, last_ap, last_beat, last_hold, last_eval = None, time.time(), 0, None, None
say("watcher on: autopilot + launch logs")
for src, r in follow():
    now = time.time()
    if src == "ap":
        last_ap = now
        e = r.get("event")
        if e == "evaluate":
            last_eval = r
            if r["go"] != last_go or r["streak"]:
                say("%s %s tick %s | debris %.1f t, EV $%+.0fk, price $%.0f | streak %s %s" % (
                    "GO" if r["go"] else "HOLD", r["best"], r["tick"], r["debris_t"] or 0, (r["ev"] or 0) / 1e3,
                    r["price"], r["streak"], "" if r["go"] else "; ".join(r["why"])[:120]))
                last_go = r["go"]
        elif e != "autopilot_start":
            say("AUTOPILOT %s %s" % (e, json.dumps({k: v for k, v in r.items() if k not in ("ts", "event", "cmd")})[:300]))
    elif src == "fl":
        e = r.get("event")
        if e == "enqueued":
            say("SENT %s" % r.get("key"))
        elif e in ("GO", "HOLD"):
            sig = (e, tuple(r.get("reasons") or []))
            if sig != last_hold:
                say("WEATHER %s %s" % (e, "; ".join(r.get("reasons") or [])[:150]))
                last_hold = sig
        elif e in LOUD_FL or "fail" in e or "error" in e:
            extra = r.get("reasons") if e == "drift_check" else {k: v for k, v in r.items() if k not in ("ts", "event")}
            if e == "drift_check":
                say("DRIFT %s %s %s" % ("OK" if r.get("ok") else "STOP", r.get("actions"), extra or ""))
            else:
                say("%s %s" % (e, json.dumps(extra, default=str)[:250]))
    if now - last_ap > 90:
        say("ALARM autopilot silent for %.0f s (check scripts/run_forever.sh)" % (now - last_ap))
        last_ap = now
    if now - last_beat > 300 and last_eval:
        r = last_eval
        say("heartbeat tick %s: %s %s, debris %.1f t, EV $%+.0fk" % (r["tick"], r["best"], "GO" if r["go"] else "HOLD",
                                                                  r["debris_t"] or 0, (r["ev"] or 0) / 1e3))
        last_beat = now
