"""First-orbit autopilot: watch free conditions, then fuel and launch once.

Reads conditions from the recorder's SQLite (free) plus GET /v1/catalog (free).
Never calls /company/state or /company/telemetry.

Sequence, each step confirmed by an `action_receipt` before the next:
  prep:   upload_flight_software (flight/ascent.py) -> bind_flight_software
  go:     spot_trade lox/lch4/lh2 -> refuel_assembly -> launch_transit sso_polar
Then waits for `flight_playback` and logs the outcome.

Progress is journaled in data/first_launch_state.json so a restart never re-buys.
Any receipt with ok=false stops the script: a human decides what next.

Usage (repo root, recorder must be running):
  python3 control/first_launch.py prep          # upload + bind only
  python3 control/first_launch.py watch         # wait for GO, then fuel + launch
  python3 control/first_launch.py watch --dry   # log GO/HOLD only, send nothing
"""
import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from physics.ascent_sim import simulate  # noqa: E402
DB = os.path.join(ROOT, "data", "recorder.sqlite")
STATE = os.path.join(ROOT, "data", "first_launch_state.json")
LOG = os.path.join(ROOT, "data", "first_launch.log")

ASSEMBLY = "asm_starter_lifter_1"
DEST = "sso_polar"
AZIMUTH = -15.7
PROGRAM_NAME = "bnl-ascent-v2"
# full tanks for the Starter Lifter Mk-I (S1 methalox 410 t + S2 hydrolox 110 t)
FUEL = {"lox": 414.1, "lch4": 90.2, "lh2": 15.7}

# GO gates
MAX_WIND = 20.0          # m/s; real test stand passed at 18.9, local sim at 25
MAX_LIGHTNING = 0.15
MAX_COLLISION = 60.0     # % at DEST, waived after COLLISION_WAIVE_AT
COLLISION_WAIVE_AT = dt.time(13, 30)   # local time
SIM_SEEDS = 10           # local dispersion runs at the live wind before spending
MIN_SIM_FUEL_T = 10.0    # S2 margin each sim run must keep
MAX_FUEL_SPEND = 120000.0
MIN_CASH_AFTER = 3000000.0


def load_env():
    env = {}
    with open(os.path.join(ROOT, ".env")) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k] = v.strip().strip('"').strip("'")
    return env


ENV = load_env()
API = ENV.get("SPACERACE_API_URL", "https://space-race.durableintel.com").rstrip("/")
TOKEN = ENV["SPACERACE_TOKEN"]


def log(event, **kw):
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "event": event}
    rec.update(kw)
    line = json.dumps(rec)
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f:
            return json.load(f)
    return {}


def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE)


def http(method, path, body=None, auth=True):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if auth:
        req.add_header("Authorization", "Bearer " + TOKEN)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, json.loads(r.read().decode() or "null")


def post_actions(actions, key):
    """Enqueue a batch. Safe to retry: the idempotency key dedupes."""
    body = {"actions": actions, "idempotency_key": key}
    for wait in (0.35, 0.8, 1.6, None):
        try:
            status, resp = http("POST", "/v1/company/actions", body)
            log("enqueued", key=key, status=status, resp=resp)
            return resp
        except urllib.error.HTTPError as e:
            text = e.read().decode()[:500]
            if e.code in (429, 502, 503, 504) and wait:
                time.sleep(wait)
                continue
            log("enqueue_failed", key=key, status=e.code, body=text)
            raise SystemExit(2)
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            if wait:
                time.sleep(wait)
                continue
            log("enqueue_failed", key=key, error=str(e))
            raise SystemExit(2)


def db():
    con = sqlite3.connect("file:" + DB + "?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def max_seq():
    with db() as con:
        return con.execute("select coalesce(max(seq),0) from packets").fetchone()[0]


def latest_pulse():
    with db() as con:
        r = con.execute("select tick, received_at, data_json from packets where kind='telemetry_pulse' "
                        "order by seq desc limit 1").fetchone()
    if not r:
        return None
    d = json.loads(r["data_json"])
    d["_tick"] = r["tick"]
    d["_received_at"] = r["received_at"]
    return d


def packets_after(seq, kinds):
    q = "select seq, tick, kind, data_json from packets where seq > ? and kind in (%s) order by seq" % (
        ",".join("?" * len(kinds)))
    with db() as con:
        return [(r["seq"], r["kind"], json.loads(r["data_json"])) for r in con.execute(q, [seq] + list(kinds))]


def wait_receipts(after_seq, matchers, timeout=40):
    """Wait until every matcher (list of keyword lists) has a receipt. Any ok=false receipt stops us."""
    found = {}
    deadline = time.time() + timeout
    while time.time() < deadline:
        for seq, kind, d in packets_after(after_seq, ["action_receipt"]):
            summ = (d.get("summary") or "").lower()
            if d.get("ok") is False:
                log("receipt_failed", seq=seq, receipt=d)
                raise SystemExit(3)
            for i, words in enumerate(matchers):
                if i not in found and all(w in summ for w in words):
                    found[i] = d
                    log("receipt_ok", seq=seq, receipt=d)
        if len(found) == len(matchers):
            return [found[i] for i in range(len(matchers))]
        time.sleep(1.0)
    log("receipt_timeout", wanted=matchers, got=list(found.values()))
    raise SystemExit(4)


def my_assembly(pulse):
    for a in pulse.get("assemblies") or []:
        if a.get("assembly_id") == ASSEMBLY:
            return a
    return None


# ---------------------------------------------------------------- prep

def prep(st):
    src = open(os.path.join(ROOT, "flight", "ascent.py")).read()
    if not st.get("program_id"):
        s0 = max_seq()
        post_actions([{"kind": "upload_flight_software", "name": PROGRAM_NAME, "phase": "ascent",
                       "source": src}], "bnl-first-%s-upload" % PROGRAM_NAME)
        r = wait_receipts(s0, [["gnc-"]])[0]
        st["program_id"] = r.get("created_id")
        save_state(st)
    if not st.get("bound"):
        s0 = max_seq()
        post_actions([{"kind": "bind_flight_software", "assembly_id": ASSEMBLY, "phase": "ascent",
                       "program_id": st["program_id"]}], "bnl-first-%s-bind" % PROGRAM_NAME)
        wait_receipts(s0, [["bound"]])
        st["bound"] = True
        save_state(st)
    log("prep_done", program_id=st["program_id"])


# ---------------------------------------------------------------- go/hold

_cat = {"t": 0, "data": None}


def catalog():
    if time.time() - _cat["t"] > 20 or _cat["data"] is None:
        try:
            _, _cat["data"] = http("GET", "/v1/catalog", auth=False)
            _cat["t"] = time.time()
        except Exception as e:
            log("catalog_error", error=str(e))
    return _cat["data"]


def go_check(st):
    reasons = []
    p = latest_pulse()
    if p is None:
        return False, ["no telemetry in recorder"], {}
    age = (dt.datetime.now(dt.timezone.utc) -
           dt.datetime.fromisoformat(p["_received_at"].replace("Z", "+00:00"))).total_seconds()
    wx = p.get("home_weather") or {}
    a = my_assembly(p) or {}
    c = catalog() or {}
    node = next((n for n in c.get("nodes", []) if n.get("id") == DEST), {})
    risk = node.get("collision_risk_pct")
    shocks = [s.get("kind") or s.get("id") for s in (c.get("active_shocks") or [])]
    info = {"tick": p["_tick"], "clearance": wx.get("clearance"), "wind": round(wx.get("wind_shear_ms", 99), 1),
            "lightning": round(wx.get("lightning_risk", 1), 3), "collision_pct": risk and round(risk, 1),
            "shocks": shocks, "fuel_t": a.get("fuel_t"), "cash": p.get("cash")}

    if age > 15:
        reasons.append("recorder stale (%ds)" % age)
    if wx.get("clearance") != "clear":
        reasons.append("weather %s" % wx.get("clearance"))
    if wx.get("wind_shear_ms", 99) > MAX_WIND:
        reasons.append("wind %.1f > %.0f" % (wx.get("wind_shear_ms"), MAX_WIND))
    if wx.get("lightning_risk", 1) > MAX_LIGHTNING:
        reasons.append("lightning %.2f" % wx.get("lightning_risk"))
    if not a or a.get("node_id") != "earth_saxavord" or a.get("in_transit"):
        reasons.append("rocket not on pad")
    if a.get("has_fault") or (a.get("health") or 0) < 0.99:
        reasons.append("rocket fault/health")
    if p.get("in_transit_count"):
        reasons.append("something in transit")
    if any(s and any(w in str(s).lower() for w in ("flare", "cme", "solar", "storm")) for s in shocks):
        reasons.append("space weather %s" % shocks)
    waived = dt.datetime.now().time() >= COLLISION_WAIVE_AT
    if risk is None:
        reasons.append("no collision data")
    elif risk > MAX_COLLISION and not waived:
        reasons.append("collision %.0f%% > %.0f%% (waived at %s)" % (risk, MAX_COLLISION, COLLISION_WAIVE_AT))
    if not st.get("bound"):
        reasons.append("program not bound (run prep)")
    return not reasons, reasons, info


# ---------------------------------------------------------------- launch sequence

def fuel_cost_estimate():
    c = catalog() or {}
    prices = (c.get("spot_prices_by_hub") or {}).get("earth_saxavord") or {}
    total = 0.0
    for k, t in FUEL.items():
        if k not in prices:
            return None
        total += t * prices[k] * 1.10   # ask spread 1.07 + AMM impact margin
    return total


def buy_fuel(st):
    p = latest_pulse()
    cost = fuel_cost_estimate()
    if cost is None or cost > MAX_FUEL_SPEND or (p.get("cash") or 0) - cost < MIN_CASH_AFTER:
        log("spend_blocked", estimate=cost, cash=p.get("cash"))
        raise SystemExit(5)
    s0 = max_seq()
    acts = [{"kind": "spot_trade", "node_id": "earth_saxavord", "commodity": k, "delta_tonnes": t}
            for k, t in FUEL.items()]
    log("buying_fuel", estimate_usd=round(cost), actions=acts)
    post_actions(acts, "bnl-first-launch-buy-fuel-1")
    wait_receipts(s0, [[k] for k in FUEL])
    st["fuel_bought"] = True
    save_state(st)


def refuel(st):
    s0 = max_seq()
    act = {"kind": "refuel_assembly", "assembly_id": ASSEMBLY}
    act.update({k + "_tonnes": t for k, t in FUEL.items()})
    post_actions([act], "bnl-first-launch-refuel-1")
    wait_receipts(s0, [["asm_starter_lifter_1"]])
    st["refueled"] = True
    save_state(st)


def launch(st):
    s0 = max_seq()
    act = {"kind": "launch_transit", "assembly_id": ASSEMBLY, "destination_node": DEST,
           "launch_azimuth_deg": AZIMUTH}
    post_actions([act], "bnl-first-launch-go-1")
    r = wait_receipts(s0, [["asm_starter_lifter_1"]], timeout=60)[0]
    st["launched"] = True
    st["launch_receipt"] = r
    st["launch_seq"] = s0
    save_state(st)


def await_playback(st, timeout=1200):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for seq, kind, d in packets_after(st["launch_seq"], ["flight_playback"]):
            if d.get("assembly_id") == ASSEMBLY:
                keep = {k: d.get(k) for k in ("id", "outcome", "diagnostic", "achieved_apoapsis_m",
                                               "achieved_periapsis_m", "propellant_remaining_t", "to_node", "events")}
                log("flight_result", seq=seq, **keep)
                st["result"] = keep
                save_state(st)
                return
        time.sleep(2.5)
    log("playback_timeout")


def sim_gate(wind):
    """Fly flight/ascent.py in the local twin (matches the real test stand, see physics/check_sim.py)."""
    script = os.path.join(ROOT, "flight", "ascent.py")
    bad = []
    for seed in [None] + list(range(SIM_SEEDS)):
        r = simulate(script, AZIMUTH, wind, seed)
        if r["outcome"] != "success" or r["propellant_remaining_t"] < MIN_SIM_FUEL_T:
            bad.append({"seed": seed, "outcome": r["outcome"], "fuel_t": round(r["propellant_remaining_t"], 1)})
    log("sim_gate", wind=round(wind, 1), runs=SIM_SEEDS + 1, failures=bad)
    return not bad


def watch(st, dry):
    last = None
    last_t = 0
    while True:
        ok, reasons, info = go_check(st)
        sig = (ok, tuple(reasons))
        if sig != last or time.time() - last_t > 30:
            log("GO" if ok else "HOLD", reasons=reasons, **info)
            last, last_t = sig, time.time()
        if ok and sim_gate(latest_pulse()["home_weather"]["wind_shear_ms"]) and not dry:
            break
        time.sleep(2.5)
    if not st.get("fuel_bought"):
        buy_fuel(st)
    if not st.get("refueled"):
        refuel(st)
    time.sleep(3)
    p = latest_pulse()
    log("fuel_check", fuel_t=(my_assembly(p) or {}).get("fuel_t"))
    # final check right before liftoff (weather can flip within a tick;
    # a scrub at execution holds safely on the pad since weather_override is false)
    while True:
        ok, reasons, info = go_check(st)
        if ok:
            break
        log("HOLD_FUELED", reasons=reasons, **info)
        time.sleep(2.5)
    log("LAUNCH", **info)
    launch(st)
    await_playback(st)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prep", "watch", "status"])
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    st = load_state()
    if a.cmd == "status":
        ok, reasons, info = go_check(st)
        print(json.dumps({"go": ok, "reasons": reasons, "info": info, "state": st}, indent=1))
    elif a.cmd == "prep":
        prep(st)
    else:
        if st.get("launched"):
            log("already_launched", state=st)
            return
        watch(st, a.dry)


if __name__ == "__main__":
    main()
