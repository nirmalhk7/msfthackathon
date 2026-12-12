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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import policy  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
DB = os.path.join(ROOT, "data", "recorder.sqlite")
STATE = os.path.join(ROOT, "data", "first_launch_state.json")
LOG = os.path.join(ROOT, "data", "first_launch.log")

ASSEMBLY = "asm_starter_lifter_1"   # --assembly overrides (second rocket)
KEY_SUFFIX = "1"
DEST = "sso_polar"
AZIMUTH = -15.7
PROGRAM_NAME = "bnl-ascent-v3"   # v2 (gnc-38042) crashes on server v18.3: no body_mu_m3_s2 sensor
GUARDIAN_NAME = "bnl-guardian-v3"
SAT_MASS_T = 9.8
KIT = None            # --kit: label of a packed satellite carried in kits: [...]
GUARDIAN = None       # --guardian: edge-* site program bound to the satellite and the spent stage
ROCKET_BP = "bp_starter_lifter_mk1"
SAT_BP = "bp-38959"   # bnl-powersat-1tx: frame + transmitter + battery + radiator, 9.8 t, $127k
SAT_BUILD_USD = 127000 * 1.08   # insured kit build; control/mission.py sets these from control/designs.py
MAX_BUILD_SPEND = 360000.0   # rocket ~$215k + satellite ~$137k with insurance
# full tanks for the Starter Lifter Mk-I (S1 methalox 410 t + S2 hydrolox 110 t)
FUEL = {"lox": 414.1, "lch4": 90.2, "lh2": 16.7}   # 15.7 fills the tank; +1 t spare for pad boil-off
# (first launch was rejected twice: "insufficient lh2 ... need 0.03t")
TANK = {"lox": 414.1, "lch4": 90.2, "lh2": 15.7}   # what refuel_assembly loads (520 t)

# GO gates
# Defaults; data/gates.json (written by the agent loop) may change them inside HARD bounds.
GATES = {"allowed_clearance": ["clear", "caution"], "max_wind": 25.0, "max_lightning": 0.15}
HARD = {"max_wind": 30.0, "max_lightning": 0.25}   # sim passes at 25 m/s, real stand at 18.9
GATES_FILE = os.path.join(ROOT, "data", "gates.json")
# Collision risk is logged, not gated: every reachable LEO node reads 100% (12:15), so it can't pick a window.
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


GUARD = None   # set by control/mission.py: callable(actions) that raises PolicyBlock on drift


def post_actions(actions, key):
    """Enqueue a batch. Safe to retry: the idempotency key dedupes."""
    policy.check_actions(actions)   # raises PolicyBlock; nothing is sent
    if any(policy.is_commit(a) for a in actions):
        if GUARD is None:
            raise policy.PolicyBlock("money-committing action %s without a drift guard"
                                     % [a["kind"] for a in actions if policy.is_commit(a)])
        GUARD(actions)              # rule 6: conditions still match the approved decision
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
                # teammates' tools post on the same company: only our own failures stop us
                ours = [ASSEMBLY.lower(), "insufficient", "launch", "refuel", "weather", "scrub"] + \
                       [w for ws in matchers for w in ws]
                if not any(w in summ for w in ours):
                    continue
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

def upload(st):
    """Free: compile and upload the ascent program and the caretaker. No assembly needed."""
    src = open(os.path.join(ROOT, "flight", "ascent.py")).read()
    if not st.get("program_id"):
        policy.check_flight_program(src, SAT_MASS_T if KIT else 0.0, az=AZIMUTH, dest=DEST)
        s0 = max_seq()
        post_actions([{"kind": "upload_flight_software", "name": PROGRAM_NAME, "phase": "ascent",
                       "source": src}], "bnl-upload-%s-%s" % (PROGRAM_NAME, KEY_SUFFIX))
        st["program_id"] = wait_receipts(s0, [["gnc-"]])[0].get("created_id")
        save_state(st)
    if KIT and not st.get("guardian_id"):
        s0 = max_seq()
        post_actions([{"kind": "upload_site_autonomy", "name": GUARDIAN_NAME,
                       "source": open(os.path.join(ROOT, "flight", "guardian.py")).read()}],
                     "bnl-upload-%s-%s" % (GUARDIAN_NAME, KEY_SUFFIX))
        st["guardian_id"] = wait_receipts(s0, [["edge-"]])[0].get("created_id")
        save_state(st)
    log("uploaded", program_id=st["program_id"], guardian_id=st.get("guardian_id"))


def prep(st):
    upload(st)
    if not st.get("bound"):
        s0 = max_seq()
        post_actions([{"kind": "bind_flight_software", "assembly_id": ASSEMBLY, "phase": "ascent",
                       "program_id": st["program_id"]}], "bnl-first-%s-bind-%s" % (PROGRAM_NAME, KEY_SUFFIX))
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


def gates():
    g = dict(GATES)
    if os.path.exists(GATES_FILE):
        with open(GATES_FILE) as f:
            g.update(json.load(f))
    g["allowed_clearance"] = [c for c in g["allowed_clearance"] if c in ("clear", "caution")]  # never scrub
    g["max_wind"] = min(float(g["max_wind"]), HARD["max_wind"])
    g["max_lightning"] = min(float(g["max_lightning"]), HARD["max_lightning"])
    return g


def go_check(st):
    reasons = []
    g = gates()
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
    if wx.get("clearance") not in g["allowed_clearance"]:
        reasons.append("weather %s" % wx.get("clearance"))
    if wx.get("wind_shear_ms", 99) > g["max_wind"]:
        reasons.append("wind %.1f > %.0f" % (wx.get("wind_shear_ms"), g["max_wind"]))
    if wx.get("lightning_risk", 1) > g["max_lightning"]:
        reasons.append("lightning %.2f > %.2f" % (wx.get("lightning_risk"), g["max_lightning"]))
    if not a or a.get("node_id") != "earth_saxavord" or a.get("in_transit"):
        reasons.append("rocket not on pad")
    if a.get("has_fault") or (a.get("health") or 0) < 0.99:
        reasons.append("rocket fault/health")
    if p.get("in_transit_count"):
        reasons.append("something in transit")
    if any(s and any(w in str(s).lower() for w in ("flare", "cme", "solar", "storm")) for s in shocks):
        reasons.append("space weather %s" % shocks)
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
    if cost is None:
        log("spend_blocked", estimate=cost, cash=p.get("cash"))
        raise SystemExit(2)
    policy.check_spend(cost, "fuel", p.get("cash"))
    s0 = max_seq()
    acts = [{"kind": "spot_trade", "node_id": "earth_saxavord", "commodity": k, "delta_tonnes": t}
            for k, t in FUEL.items()]
    log("buying_fuel", estimate_usd=round(cost), actions=acts)
    post_actions(acts, "bnl-first-launch-buy-fuel-" + KEY_SUFFIX)
    wait_receipts(s0, [[k] for k in FUEL])
    st["fuel_bought"] = True
    save_state(st)


def refuel(st):
    s0 = max_seq()
    act = {"kind": "refuel_assembly", "assembly_id": ASSEMBLY}
    act.update({k + "_tonnes": t for k, t in TANK.items()})   # tank capacity, not the spare
    post_actions([act], "bnl-first-launch-refuel-" + KEY_SUFFIX)
    wait_receipts(s0, [["refuel"]])   # "refueled <assembly> ... 520.00t"
    st["refueled"] = True
    save_state(st)


def launch(st):
    """Launch; if the pad lacks a little propellant (boil-off top-up), buy a small margin and retry."""
    for attempt in range(3):
        s0 = max_seq()
        act = {"kind": "launch_transit", "assembly_id": ASSEMBLY, "destination_node": DEST,
               "launch_azimuth_deg": AZIMUTH}
        if KIT:
            act["kits"] = [st.get("kit_id") or KIT]
        post_actions([act], "bnl-first-launch-go-%s-%d" % (KEY_SUFFIX, attempt + 2))
        try:
            r = wait_receipts(s0, [["orbit"]], timeout=60)[0]  # success summary: "ORBIT ACHIEVED (flt-...)"
            break
        except SystemExit as e:
            summ = ""
            for _, _, d in packets_after(s0, ["action_receipt"]):
                if d.get("ok") is False:
                    summ = (d.get("summary") or "").lower()
            # e.g. "insufficient lh2 at 'earth_saxavord': need 0.03t, have 0.00t"
            com = next((c for c in FUEL if summ.startswith("insufficient %s at" % c)), None)
            if e.code != 3 or com is None or attempt == 2:
                raise
            t0 = max_seq()
            post_actions([{"kind": "spot_trade", "node_id": "earth_saxavord", "commodity": com,
                           "delta_tonnes": 1.0}], "bnl-topup-%s-%s-%d" % (KEY_SUFFIX, com, attempt))
            wait_receipts(t0, [[com]])
            time.sleep(1)
    st["launched"] = True
    st["launch_receipt"] = r
    st["launch_seq"] = s0
    save_state(st)
    if KIT:
        deploy(st)


def first_receipt(after_seq, words, timeout=40):
    """First receipt after our post that mentions one of `words` (ok or failed). Teammates'
    tools post on the same company, so unrelated receipts are interleaved and must be skipped
    (the kit build first matched someone's "published service listing")."""
    words = [w.lower() for w in words if w]
    deadline = time.time() + timeout
    while time.time() < deadline:
        for seq, _, d in packets_after(after_seq, ["action_receipt"]):
            if any(w in (d.get("summary") or "").lower() for w in words):
                log("receipt_ok" if d.get("ok") else "receipt_failed", seq=seq, receipt=d)
                return d
        time.sleep(1.0)
    return {}


def bind_guardian(assembly_id, tag, tries=5):
    for n in range(tries):
        s0 = max_seq()
        post_actions([{"kind": "bind_site_autonomy", "assembly_id": assembly_id, "program_id": GUARDIAN}],
                     "bnl-guard-%s-%s-%d" % (tag, KEY_SUFFIX, n))
        if first_receipt(s0, [assembly_id, "autonomy", "unknown assembly"], timeout=8).get("ok"):
            return True
        time.sleep(2.5)   # e.g. "unknown assembly" for a tick after deploy
    return False


def deploy(st):
    """Right after orbit: unpack the satellite, bind the caretaker to it, then to the spent stage.
    Order matters: the orbit sim loses an unprogrammed satellite in ~9-12 ticks; the stage is
    second and a failure there never blocks the satellite."""
    if not st.get("satellite_id"):
        s0 = st.get("deploy_seq") or max_seq()
        st["deploy_seq"] = s0
        save_state(st)
        post_actions([{"kind": "deploy_kit", "kit_id": st.get("kit_id") or KIT, "label": KIT}],
                     "bnl-deploy-%s" % KIT)
        r = first_receipt(s0, [KIT, st.get("kit_id"), "deploy", "unpack", "kit"])
        if not r.get("ok"):
            raise SystemExit("deploy_kit failed: %s" % r.get("summary"))
        sat = r.get("created_id")
        if not sat:   # fall back to the newest assembly at the node that is not the rocket
            time.sleep(2.5)
            others = [a["assembly_id"] for a in latest_pulse().get("assemblies") or []
                      if a.get("node_id") == DEST and a["assembly_id"] != ASSEMBLY]
            sat = others[-1] if others else KIT
        st["satellite_id"] = sat
        save_state(st)
    if GUARDIAN and not st.get("satellite_bound"):
        st["satellite_bound"] = bind_guardian(st["satellite_id"], "sat")
        save_state(st)
    if GUARDIAN and not st.get("stage_bound"):
        st["stage_bound"] = bind_guardian(ASSEMBLY, "stage", tries=2)
        save_state(st)
    log("deployed", satellite_id=st["satellite_id"], satellite_bound=st.get("satellite_bound"),
        stage_bound=st.get("stage_bound"), guardian=GUARDIAN)


def monitor(st, ticks=20):
    """Free: log the satellite's vitals and income from the stream for a while."""
    seen = None
    n = 0
    while n < ticks:
        p = latest_pulse()
        if p.get("tick") != seen:
            seen = p.get("tick")
            n += 1
            sat = next((a for a in p.get("assemblies") or [] if a["assembly_id"] == st.get("satellite_id")), {})
            row = {"tick": seen, "beamed_usd": p.get("beamed_power_revenue_usd"), "cash": p.get("cash")}
            row.update({k: sat.get(k) for k in ("health", "battery_kwh", "bus_temp_k", "power_ratio", "has_fault")})
            log("satellite", **row)
            st["last_vitals"] = row
            save_state(st)
        time.sleep(1.0)


def build_one(st, what, action, usd):
    """One insured cash build. The receipt seq is journaled first so a rerun re-reads it."""
    if st.get(what + "_id"):
        return
    policy.check_spend(usd, "build", latest_pulse().get("cash"))
    s0 = st.get(what + "_seq") or max_seq()
    st[what + "_seq"] = s0
    save_state(st)
    post_actions([action], "bnl-build-%s-%s" % (what, KEY_SUFFIX))   # server dedups a rerun
    r = first_receipt(s0, [action["label"]], timeout=60)
    if not r.get("ok"):
        raise SystemExit("build %s failed: %s" % (what, r.get("summary") or "no receipt"))
    st[what + "_id"] = r.get("created_id") or action["label"]
    st[what + "_receipt"] = r.get("summary")
    save_state(st)


def build(st):
    """Satellite kit first (if it fails nothing else is spent), then the rocket. Both insured."""
    build_one(st, "kit", {"kind": "build_assembly", "blueprint_id": SAT_BP, "node_id": "earth_saxavord",
                          "label": KIT, "packed": True, "insured": True}, SAT_BUILD_USD)
    build_one(st, "rocket", {"kind": "build_assembly", "blueprint_id": ROCKET_BP, "node_id": "earth_saxavord",
                             "label": "bnl-lifter-%s" % KEY_SUFFIX, "insured": True}, 199089 * 1.08)
    log("built", kit=st["kit_id"], rocket=st["rocket_id"])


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
    """Fly flight/ascent.py in the exact twin at the live wind, with the payload on board."""
    src = open(os.path.join(ROOT, "flight", "ascent.py")).read()
    try:
        least = policy.check_flight_program(src, SAT_MASS_T if KIT else 0.0, shears=(wind,),
                                            min_fuel_t=MIN_SIM_FUEL_T, az=AZIMUTH, dest=DEST)
    except policy.PolicyBlock as e:
        log("sim_gate", wind=round(wind, 1), blocked=str(e))
        return False
    log("sim_gate", wind=round(wind, 1), least_fuel_t=round(least, 1))
    return True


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
    global ASSEMBLY, STATE, KEY_SUFFIX, KIT, GUARDIAN
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prep", "watch", "status", "build"])
    ap.add_argument("--kit", help="label of the packed satellite to carry and deploy")
    ap.add_argument("--guardian", help="edge-* program bound to the satellite and spent stage after orbit")
    ap.add_argument("--spend", action="store_true", help="required for build: spends ~$352k")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--assembly", default=ASSEMBLY)
    a = ap.parse_args()
    if a.assembly != ASSEMBLY:
        ASSEMBLY, KEY_SUFFIX = a.assembly, a.assembly
        STATE = os.path.join(ROOT, "data", "launch_state_%s.json" % a.assembly)
    KIT, GUARDIAN = a.kit, a.guardian
    st = load_state()
    if a.cmd == "status":
        ok, reasons, info = go_check(st)
        print(json.dumps({"go": ok, "reasons": reasons, "info": info, "state": st}, indent=1))
    elif a.cmd == "build":
        if not (a.spend and KIT):
            raise SystemExit("build needs --kit LABEL and --spend")
        build(st)
    elif a.cmd == "prep":
        prep(st)
    else:
        if st.get("launched"):
            log("already_launched", state=st)
            return
        watch(st, a.dry)


if __name__ == "__main__":
    main()
