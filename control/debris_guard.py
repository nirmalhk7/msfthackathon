"""Debris guard: decide when to hold a launch, repack a satellite or scrap a spent stage.

Why: both in-orbit losses came from debris shrapnel wear, which dodging does not stop.
Measured on three craft (rocket 1, the m1 stage and the m1 satellite):

    health lost per tick = 0.018% x tonnes of debris at the node   (while the craft is powered)

    rocket 1   ~85 t at sso_polar    -1.6% per tick
    mission m1 166-180 t             -3.0% per tick
    any craft with power_ratio < 0.3  0.0% per tick (17 ticks), but it cannot dodge and gets struck

This file only decides. It sends nothing and spends nothing: `decide()` and `launch_gate()` are
pure functions that return proposed game actions for the executor (control/watchdog.py through
control/policy.py) to send. It reads debris two ways:
  1. tonnes at the node, when the caller has it (public /v1/catalog nodes[].orbital_debris_t);
  2. our own health drop, turned back into tonnes ("implied debris"), when it does not.

  python3 control/debris_guard.py --replay 3437 3492      # what it would have done on mission m1
  python3 control/debris_guard.py --replay 1876 1925      # ... and on rocket 1
  python3 control/debris_guard.py --gate 0.1 --ticks-left 1900 --income 550 --cost 440000
"""
import argparse
import json
import os
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "shared", "space-race-data.sqlite")

WEAR_PER_TONNE = 0.00018    # health per tick per tonne of debris, fitted to the two flights
BASE_WEAR = 5.5e-05         # /v1/catalog processes.physics.base_wear_per_tick
REPACK_MIN_HEALTH = 0.50    # server: "assembly health must be >= 50% to repack"
REPACK_AT = 0.60            # act with margin: a refused repack loses the asset
SUSTAINABLE_WEAR = 0.001    # 0.1% per tick (about 5 t): above this a satellite cannot pay back
STRIKE_DROP = 0.08          # a single-tick drop this large is a strike, not wear
POWERED = 0.3               # below this power ratio we saw no wear (and no dodging)


def wear_per_tick(debris_t):
    return BASE_WEAR + WEAR_PER_TONNE * max(0.0, debris_t)


def implied_debris_t(health_drop_per_tick):
    """Tonnes of debris that would explain an observed per-tick health drop."""
    return max(0.0, (health_drop_per_tick - BASE_WEAR) / WEAR_PER_TONNE)


def ticks_until(health, floor, debris_t):
    w = wear_per_tick(debris_t)
    return float("inf") if health <= floor else (health - floor) / w


def launch_gate(debris_t, ticks_left, income_per_tick, cost_usd, margin=1.0):
    """GO only if the satellite can earn its cost back before it must be repacked.

    Income falls with health, so earnings over t ticks are income * (t - wear * t^2 / 2).
    """
    w = wear_per_tick(debris_t)
    t = min(ticks_left, (1.0 - REPACK_AT) / w)
    earned = income_per_tick * (t - 0.5 * w * t * t)
    ok = earned >= cost_usd * margin
    return {"go": ok, "debris_t": debris_t, "wear_pct_per_tick": round(w * 100, 4), "productive_ticks": int(t),
            "expected_income_usd": round(earned), "cost_usd": cost_usd,
            "reason": ("income covers cost" if ok else
                       "expected income $%.0fk is below the $%.0fk cost: %d productive ticks at %.2f%% wear per tick"
                       % (earned / 1e3, cost_usd / 1e3, t, w * 100))}


def is_stage(craft):
    """A spent launcher stage: it earns nothing in orbit and turns into debris next to our satellite."""
    return "lifter" in (craft.get("label") or "").lower() or craft.get("role") == "stage"


def observed_wear(history):
    """Average per-tick health drop over the recent powered, strike-free ticks (None if unknown)."""
    drops = []
    for prev, cur in zip(history, history[1:]):
        d = (prev.get("health") or 0.0) - (cur.get("health") or 0.0)
        powered = (cur.get("power_ratio") if cur.get("power_ratio") is not None else 1.0) >= POWERED
        if powered and 0.0 <= d < STRIKE_DROP:
            drops.append(d)
    return sum(drops[-3:]) / len(drops[-3:]) if drops else None


def decide(craft, history, node_debris_t=None):
    """One craft, one tick. Returns {"action": ..., "why": ..., "game_action": dict or None}.

    craft: latest telemetry row (assembly_id, label, node_id, health, power_ratio, ...)
    history: earlier rows for this craft, oldest first (may be empty)
    node_debris_t: tonnes at the craft's node if known, else None (then the health drop is used)
    """
    aid, health = craft.get("assembly_id"), craft.get("health") or 0.0
    rows = list(history) + [craft]
    seen = observed_wear(rows)
    debris = node_debris_t if node_debris_t is not None else (implied_debris_t(seen) if seen is not None else None)
    wear = wear_per_tick(debris) if debris is not None else None
    out = {"craft": aid, "health": health, "debris_t": None if debris is None else round(debris, 1),
           "wear_pct_per_tick": None if wear is None else round(wear * 100, 3), "game_action": None}

    def act(action, why, game=None):
        out.update(action=action, why=why, game_action=game)
        return out

    if is_stage(craft):
        return act("scrap", "spent stage: it cannot earn, and if it shatters it adds debris beside our satellite",
                   {"kind": "scrap_assembly", "assembly_id": aid})
    if health < REPACK_MIN_HEALTH:
        return act("too_late", "health %.2f is under the 0.50 repack limit; keep it powered so it still dodges" % health)
    if health <= REPACK_AT:
        return act("repack", "health %.2f reached the %.2f repack line" % (health, REPACK_AT),
                   {"kind": "repack_assembly", "assembly_id": aid})
    if wear is None:
        return act("watch", "no wear reading yet")
    if wear > SUSTAINABLE_WEAR:
        left = ticks_until(health, REPACK_MIN_HEALTH, debris)
        return act("repack", "wear %.2f%% per tick (about %.0f t of debris): %.0f ticks until it can no longer be "
                   "repacked, and it cannot pay back at this rate" % (wear * 100, debris, left),
                   {"kind": "repack_assembly", "assembly_id": aid})
    return act("stay", "wear %.3f%% per tick is sustainable" % (wear * 100))


def decide_kit(kit_id, node_debris_t, redeploy_below_t=2.0):
    """A stowed kit takes no damage. Deploy it only when the node is clean."""
    if node_debris_t is not None and node_debris_t < redeploy_below_t:
        return {"action": "deploy", "why": "node debris %.1f t is under %.1f t" % (node_debris_t, redeploy_below_t),
                "game_action": {"kind": "deploy_kit", "kit_id": kit_id}}
    return {"action": "keep_stowed", "why": "node debris %s t; a stowed kit takes no damage" % node_debris_t,
            "game_action": None}


# --------------------------------------------------------------------------- replay on recorded ticks

def replay(lo, hi, db=DB, debris=None, verbose=True):
    """Run decide() over recorded telemetry. Returns the first non-trivial decision per craft."""
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    hist, first, income, last_rev = {}, {}, {}, None
    for tick, dj in con.execute("SELECT tick, data_json FROM packets WHERE kind='telemetry_pulse' "
                                "AND tick BETWEEN ? AND ? ORDER BY tick", (lo, hi)):
        p = json.loads(dj)
        rev = p.get("beamed_power_revenue_usd")
        earned = (rev - last_rev) if (rev is not None and last_rev is not None) else 0.0
        last_rev = rev if rev is not None else last_rev
        for a in p.get("assemblies") or []:
            if str(a.get("node_id", "")).startswith("earth"):
                continue
            aid = a["assembly_id"]
            h = hist.setdefault(aid, [])
            if h and h[-1].get("_tick") == tick:
                continue
            d = decide(a, h, (debris or {}).get(a.get("node_id")))
            row = dict(a, _tick=tick)
            h.append(row)
            if not is_stage(a):
                income[aid] = income.get(aid, 0.0) + earned
            if aid not in first and d["action"] in ("repack", "scrap"):
                first[aid] = dict(d, tick=tick, label=a.get("label"), income_so_far=round(income.get(aid, 0.0)))
    if verbose:
        for aid, h in hist.items():
            f = first.get(aid)
            print("%s (%s): in orbit ticks %d-%d, health %.2f -> %.2f" % (
                aid, h[0].get("label"), h[0]["_tick"], h[-1]["_tick"], h[0]["health"], h[-1]["health"]))
            if f:
                seen = "" if f["debris_t"] is None else ", %s%% wear per tick, about %s t of debris" % (
                    f["wear_pct_per_tick"], f["debris_t"])
                print("   guard: %s at tick %d (health %.2f%s)" % (f["action"].upper(), f["tick"], f["health"], seen))
                print("          %s" % f["why"])
            else:
                print("   guard: no action proposed")
    return first


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--replay", nargs=2, type=int, metavar=("FROM_TICK", "TO_TICK"))
    ap.add_argument("--db", default=DB)
    ap.add_argument("--gate", type=float, metavar="DEBRIS_T", help="check a launch into a node with this much debris")
    ap.add_argument("--ticks-left", type=int, default=1900)
    ap.add_argument("--income", type=float, default=550.0, help="income per tick at full health")
    ap.add_argument("--cost", type=float, default=440000.0)
    a = ap.parse_args()
    if a.replay:
        replay(a.replay[0], a.replay[1], a.db)
    elif a.gate is not None:
        g = launch_gate(a.gate, a.ticks_left, a.income, a.cost)
        print(("GO: " if g["go"] else "HOLD: ") + g["reason"])
        print(json.dumps(g, indent=1))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
