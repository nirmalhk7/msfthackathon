"""ROUGH in-orbit survival sim: power, heat, health and debris, one step per game tick.

NOT an exact twin (see physics/exact_sim.py for that). Built from /docs/physics section 5
(radiator T^4 law, louver, MLI leak, 8 sub-steps per tick, battery over an 8.64 h tick), the
module table in /v1/catalog, and ONE real flight: our lost rocket, 49 ticks of rounded telemetry
(physics/fixtures/orbit_loss_flt38202.json). Heat parameters of the Starter Lifter are fitted to
that flight; satellites use catalog numbers with the rocket's heat capacity per tonne.

  python3 physics/orbit_sim.py --replay                       # how well it reproduces the lost rocket
  python3 physics/orbit_sim.py --craft rocket  --program flight/guardian.py
  python3 physics/orbit_sim.py --craft compute --program flight/guardian.py --node sso_polar

Since the second loss it also has the debris wear law (0.018% health per tonne per tick while
powered, measured on three craft) and the 15 kW cost of auto_repair.
Assumptions that come from one flight or from guesses are marked GUESS. Debris and random
faults are replayed as that flight saw them; a different orbit or tick will differ.
"""
import argparse
import json
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from exact_sim import load_step as _load  # same VM emulation (copy-on-call helpers)

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "orbit_loss_flt38202.json")
TICK_H = 8.64
SUB = 8
T_SINK = 255.0          # docs: sunlit LEO sink 245..265 K
SUNLIT = {"sso_polar": 0.93, "leo_return": 0.66, "leo_equatorial": 0.66, "leo_freeflyer": 0.66,
          "meo_ring": 0.86, "geo_ring": 0.97}
# /v1/catalog modules: draw kW, gen kW, heat kW, reject kW, storage kWh, mass t, import cost $
MOD = {
    "frame_orbital": (4.0, 0.0, 3.0, 6.0, 50.0, 3.0, 34000), "compute_cluster": (180.0, 0.0, 176.0, 24.0, 40.0, 2.4, 72000),
    "solar_array": (0.0, 120.0, 4.0, 0.0, 0.0, 0.85, 15000), "battery_bank": (0.0, 0.0, 2.0, 0.0, 850.0, 2.0, 16000),
    "radiator": (1.5, 0.0, 0.0, 180.0, 0.0, 1.0, 9000), "solar_power_transmitter": (12.0, 420.0, 68.0, 36.0, 60.0, 3.8, 68000),
}
# /v1/catalog physics block (wear) and prices from the team's live check around 13:00 PT
BASE_WEAR, OVERHEAT_WEAR_X, OVERDRIVE_WEAR_EXP, OVERDRIVE_HEAT_EXP = 5.5e-05, 4.5, 2.6, 2.0
BEAM_EFF = 0.82
PRICE_POWER, PRICE_COMPUTE = 430.0, 176.0
PARTS_T_PER_HEALTH_PCT = 180.0 / 3570.0     # GUESS: $180 per 1% health at ~$3,570/t structural_parts
REPAIR_PCT_PER_TICK = 1.0                   # GUESS: no rate in the docs
DEBRIS_WEAR_PER_T = 0.00018                 # measured on 3 craft: health per tick per tonne of node debris, while powered
REPAIR_KW = 15.0                            # measured: auto_repair drew 15 kW and browned out the spent stage
PASS_PROB = 0.2                             # autonomy stand: a debris pass about every 5 ticks
STORM_EVERY, STORM_LEN = 1000, 36           # GUESS from two storms seen in ~2,000 ticks, one lasted 36
INDUSTRIAL = ("compute_cluster", "solar_power_transmitter")     # scale with duty_cycle


def craft(kind):
    """Lumped vehicle: base/industrial draw and heat, generation, radiator cap, battery, mass."""
    if kind == "rocket":   # spent Starter Lifter upper stage; fitted to flt-38202 (see fit())
        return dict(name="Starter Lifter (empty)", mass=39.7, gen=2.57, base_draw=0.8, ind_draw=0.0,   # measured: ~1.05 kW solar at health 0.44
                   
                    base_heat=ROCKET_FIT["heat"], ind_heat=0.0, reject=ROCKET_FIT["reject"], battery=60.0,
                    heat_cap=ROCKET_FIT["cap"], cryo=True, pflops=0.0, beam_mw=0.0, cost=0)
    if kind.startswith("mods:"):       # custom design: --mods frame_orbital,solar_power_transmitter,...
        return _from_mods(kind, kind[5:].split(","))
    mods = {"compute": ["frame_orbital", "compute_cluster", "solar_array", "solar_array", "solar_array",
                        "battery_bank", "radiator", "radiator"],
            "compute3": ["frame_orbital", "compute_cluster", "solar_array", "solar_array", "solar_array",
                         "battery_bank", "radiator", "radiator", "radiator"],
            "power": ["frame_orbital", "solar_power_transmitter", "battery_bank", "radiator"]}[kind]
    return _from_mods(kind, mods)


def _from_mods(kind, mods):
    tot = lambda i, pick=lambda m: True: sum(MOD[m][i] for m in mods if pick(m))
    ind = lambda m: m in INDUSTRIAL
    mass = tot(5)
    label = " + ".join("%dx %s" % (mods.count(m), m) for m in sorted(set(mods)))
    return dict(name="satellite (%s)" % label, mass=mass, gen=tot(1),
                base_draw=tot(0, lambda m: not ind(m)), ind_draw=tot(0, ind),
                base_heat=tot(2, lambda m: not ind(m)), ind_heat=tot(2, ind), reject=tot(3), battery=tot(4),
                heat_cap=ROCKET_FIT["cap"] / 39.7 * mass,                      # GUESS: same kWh/K per tonne
                cryo=False, pflops=4.5 * mods.count("compute_cluster"),
                beam_mw=0.42 * mods.count("solar_power_transmitter"), cost=tot(6))


# fitted by fit() to the lost rocket: steady heat kW, radiator cap kW, heat capacity kWh/K,
# and how much of the radiator still works when the bus is browned out
ROCKET_FIT = dict(heat=5.93, reject=15.56, cap=9.62, unpowered_eff=0.21)


class Orbit:
    def __init__(self, c, node="sso_polar", program=None, bind_at=0, seed=0, t0=278.3,
                 leak_at=2, flight_events=True, collision_risk=100.0, leak_b_at=None,
                 spares_t=0.0, relay=False, storms=False, horizon=8000, debris_t=0.0):
        self.c, self.node, self.prog, self.bind_at = c, node, program, bind_at
        self.rng = random.Random(seed)
        self.T, self.batt, self.health = t0, c["battery"], 1.0
        self.loop = {"loop_a": 240.0, "loop_b": 240.0}
        self.sel = "loop_a"
        self.leak_at, self.events_on, self.risk, self.leak_b_at = leak_at, flight_events, collision_risk, leak_b_at
        self.ratio, self.seu, self.ullage = 1.0, 0, 315.0 if c["cryo"] else 0.0
        self.duty, self.cryo_kw, self.heater_kw, self.evade = 1.0, 0.0, 0.0, False
        self.log, self.mem, self.revenue, self.dead = [], {}, 0.0, None
        self.spares, self.relay, self.auto_repair, self.repaired = spares_t, relay, False, 0.0
        self.debris_t, self.hits, self.brown_ticks = debris_t, 0, 0
        self.storms = []      # (start, end, severity); the one we recorded had severity 2.4
        if storms:
            t = int(self.rng.uniform(0, STORM_EVERY))
            while t < horizon:
                self.storms.append((t, t + STORM_LEN, self.rng.uniform(1.5, 3.0)))
                t += int(self.rng.uniform(0.5, 1.5) * STORM_EVERY)

    def storm(self, k):
        """(severity now or 0, ticks until the next storm starts or -1)."""
        now = max([sev for a, b, sev in self.storms if a <= k < b] or [0.0])
        nxt = min([a - k for a, b, sev in self.storms if a > k] or [-1])
        return now, nxt

    def telem(self, k):
        c = self.c
        gen = c["gen"] * SUNLIT.get(self.node, 0.66) * self.health
        return {"tick": k, "node_id": self.node, "in_transit": False, "solar_flux": 1.0, "env_temp_k": T_SINK,
                "ambient_temp_k": T_SINK, "bus_temp_k": self.T, "solar_gen_kw": gen, "nuclear_gen_kw": 0.0,
                "base_draw_kw": c["base_draw"], "full_duty_draw_kw": c["base_draw"] + c["ind_draw"],
                "heat_gen_kw": c["base_heat"] + c["ind_heat"], "heat_reject_kw": c["reject"],
                "battery_kwh": self.batt, "battery_cap_kwh": c["battery"],
                "battery_pct": 100.0 * self.batt / max(1e-9, c["battery"]), "last_power_ratio": self.ratio,
                "loop_a_kpa": self.loop["loop_a"], "loop_b_kpa": self.loop["loop_b"],
                "lox_ullage_kpa": self.ullage, "lh2_ullage_kpa": self.ullage, "lch4_ullage_kpa": self.ullage,
                "edac_seu_count": self.seu, "sel_latched": False, "health": self.health,
                "flare_active": self.storm(k)[0] > 0, "cme_eta_ticks": self.storm(k)[1],
                "repair_parts_needed_t": max(0.0, 1.0 - self.health) * 100.0 * PARTS_T_PER_HEALTH_PCT,
                "inv_structural_parts": self.spares, "fault_stress": 0.0, "orbital_debris_t": self.debris_t,
                "in_conjunction": False, "collision_risk_pct": self.risk, "has_active_fault": self.loop[self.sel if self.sel in self.loop else "loop_a"] < 120.0}

    def tick(self, k):
        c = self.c
        bound = self.prog is not None and k >= self.bind_at
        if bound:
            cmd = self.prog(self.telem(k), self.mem) or {}
            self.duty = max(0.0, min(1.5, float(cmd.get("duty_cycle", 1.0)))) if cmd.get("enabled", True) else 0.0
            self.cryo_kw = max(0.0, min(120.0, float(cmd.get("cryocooler_kw", 0.0))))
            self.heater_kw = max(0.0, min(150.0, float(cmd.get("heater_kw", 0.0))))
            loop = cmd.get("coolant_loop", self.sel)
            self.sel = {0: "stowed", 1: "loop_a", 2: "loop_b", 3: "dual"}.get(loop, loop)
            self.evade = bool(cmd.get("evade_conjunction"))
            self.auto_repair = bool(cmd.get("auto_repair"))
            if cmd.get("edac_scrub"):
                self.seu = 0
        # faults as seen on flt-38202: loop A starts leaking 32 kPa/tick, SEUs accumulate
        if self.events_on:
            if k >= self.leak_at:
                self.loop["loop_a"] = max(0.0, self.loop["loop_a"] - 32.0)
            if self.leak_b_at is not None and k >= self.leak_b_at:
                self.loop["loop_b"] = max(0.0, self.loop["loop_b"] - 32.0)   # what-if: second loop leaks too
            if k % 3 == 0:
                self.seu += 1
        sev = self.storm(k)[0]
        if sev:
            self.seu += 2
        # power over one 8.64 h tick
        gen = c["gen"] * SUNLIT.get(self.node, 0.66) * max(0.0, self.health)
        demand = (c["base_draw"] + c["ind_draw"] * self.duty + self.cryo_kw + self.heater_kw
                  + (REPAIR_KW if bound and self.auto_repair else 0.0))
        have = gen * TICK_H + self.batt
        if demand * TICK_H <= have:
            self.ratio, self.batt = 1.0, min(c["battery"], have - demand * TICK_H)
        else:
            self.ratio, self.batt = have / (demand * TICK_H), 0.0
        # heat, 8 sub-steps (docs: Q_rad = cap * louver * (T^4 - Ts^4) / 9.19e9, MLI leak)
        press = {"stowed": 0.0, "dual": max(self.loop.values())}.get(self.sel, self.loop.get(self.sel, 0.0))
        eff = min(1.0, press / 240.0) * (ROCKET_FIT["unpowered_eff"] + (1 - ROCKET_FIT["unpowered_eff"]) * self.ratio)
        over = self.duty if self.duty <= 1.0 else self.duty ** OVERDRIVE_HEAT_EXP
        q_in = c["base_heat"] + (c["ind_heat"] * over + 1.15 * self.cryo_kw + self.heater_kw) * self.ratio
        k_mli = 0.011 + 0.00075 * c["mass"]
        n = SUB * max(1, int(math.ceil(40.0 / c["heat_cap"])))   # finer steps for light craft, keeps it stable
        for _ in range(n):
            louver = max(0.045, min(1.0, (self.T - 268.0) / 18.0))
            q_rad = c["reject"] * eff * louver * (self.T ** 4 - T_SINK ** 4) / 9.190e9
            self.T += (q_in - q_rad - k_mli * (self.T - T_SINK)) * (TICK_H / n) / c["heat_cap"]
        # health: slow wear (catalog), faster when hot, overdriven or in a solar storm
        wear = BASE_WEAR * (OVERHEAT_WEAR_X if self.T > 345.0 else 1.0)
        if self.duty > 1.0:
            wear *= self.duty ** OVERDRIVE_WEAR_EXP
        if sev:
            wear *= sev * (0.5 if self.relay else 1.0)   # GUESS: storm multiplies wear; a relay halves it
        self.health -= wear
        if bound and self.auto_repair and self.spares > 0 and self.health < 1.0:
            pct = min(REPAIR_PCT_PER_TICK, (1.0 - self.health) * 100.0, self.spares / PARTS_T_PER_HEALTH_PCT)
            self.health += pct / 100.0
            self.spares -= pct * PARTS_T_PER_HEALTH_PCT
            self.repaired += pct
        if self.ratio >= 0.3:
            self.health -= DEBRIS_WEAR_PER_T * self.debris_t   # shrapnel wear: only seen on powered craft
        if self.ratio < 1.0:
            self.brown_ticks += 1
        if self.T > 395.0:
            self.health -= 0.28                       # docs: thermal runaway
        if self.T < 218.0:
            self.health -= 0.05                       # GUESS: docs say "freeze damage", no rate
        hit = False
        if self.rng.random() < PASS_PROB * self.risk / 100.0:
            # struck when unpowered (both flights) or, per the autonomy stand, when a bound program does not evade
            if self.ratio < 0.5 or (bound and not self.evade):
                self.health -= 0.14
                self.hits += 1
                hit = True
        # income while alive: thermal factor per docs, dish visible ~2/3 of ticks (GUESS)
        therm = 1.0 if 218.0 <= self.T <= 335.0 else max(0.0, 1.0 - (self.T - 335.0) / 50.0) if self.T > 335.0 else 0.0
        surplus = max(0.0, gen - demand) / gen if gen > 0 else 0.0      # only power not used on board is beamed
        coupling = {"geo_ring": 1.0, "meo_ring": 0.88, "sso_polar": 0.88}.get(self.node, 0.62)
        self.revenue += (c["pflops"] * PRICE_COMPUTE * therm * 0.66 * self.duty
                         + c["beam_mw"] * max(0.0, self.health) * TICK_H * coupling * BEAM_EFF * PRICE_POWER * surplus
                         ) * self.ratio * (self.health > 0.05)
        self.log.append(dict(tick=k, bus=self.T, batt=self.batt, ratio=self.ratio, health=self.health, hit=hit,
                             duty=self.duty, loop=self.sel))
        if self.health <= 0.05 and self.dead is None:
            self.dead = k

    def run(self, ticks):
        for k in range(ticks):
            self.tick(k)
            if self.dead is not None:
                break
        return self


def replay(verbose=True, fitp=None):
    """Fly the lost rocket again: no program for 36 ticks, then guardian v1's measured power ratios."""
    global ROCKET_FIT
    if fitp:
        ROCKET_FIT = fitp
    d = json.load(open(FIXTURE))
    rows = [r for r in d["telemetry"] if r["node"] != "earth_saxavord"]
    o = Orbit(craft("rocket"), "sso_polar", t0=rows[0]["bus_temp_k"], debris_t=88.0)   # 1.6% per tick
    err = []
    for i, real in enumerate(rows[1:], start=1):
        if real["tick"] >= d["site_program_bound_tick"]:      # v1: loop B selected, cryocooler browning out
            o.sel = "loop_b"
            first = real["tick"] == d["site_program_bound_tick"]
            o.cryo_kw = (60.0 if first else 20.0)
            o.prog, o.bind_at = (lambda t, m: {"coolant_loop": "loop_b", "cryocooler_kw": o.cryo_kw}), 0
        o.tick(i)
        err.append(o.T - real["bus_temp_k"])
        if verbose and i % 6 == 0:
            print("  tick %d: bus sim %.1f K real %.1f K | power sim %.2f real %.2f" % (
                real["tick"], o.T, real["bus_temp_k"], o.ratio, real["power_ratio"]))
    rms = math.sqrt(sum(e * e for e in err) / len(err))
    if verbose:
        print("bus temperature: rms error %.1f K, worst %.1f K over %d ticks" % (rms, max(abs(e) for e in err), len(err)))
    return rms


def fit():
    """Coordinate search of the four rocket heat parameters against the real bus temperatures."""
    best = dict(ROCKET_FIT)
    score = replay(False, dict(best))
    step = dict(heat=1.0, reject=2.0, cap=2.0, unpowered_eff=0.1)
    for _ in range(60):
        moved = False
        for key in step:
            for sign in (1, -1):
                trial = dict(best)
                trial[key] = max(0.01, trial[key] + sign * step[key])
                s = replay(False, trial)
                if s < score - 1e-6:
                    best, score, moved = trial, s, True
        if not moved:
            step = {k: v / 2 for k, v in step.items()}
    print("fit:", {k: round(v, 2) for k, v in best.items()}, "rms %.2f K" % score)
    return best


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--replay", action="store_true")
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--craft", choices=["rocket", "compute", "compute3", "power"])
    ap.add_argument("--mods", help="custom satellite: comma-separated module kinds (see MOD)")
    ap.add_argument("--leak-b-at", type=int, help="what-if: loop B also starts leaking at this tick")
    ap.add_argument("--debris", type=float, default=0.0, help="tonnes of debris at the node (wear 0.018%% per tonne per tick)")
    ap.add_argument("--spares", type=float, default=0.0, help="tonnes of structural_parts carried for repairs")
    ap.add_argument("--relay", action="store_true", help="add a comms_relay (assumed to halve storm wear)")
    ap.add_argument("--storms", action="store_true", help="random solar storms (frequency and effect are guesses)")
    ap.add_argument("--program", help="step_site program file; omit for no caretaker")
    ap.add_argument("--bind-at", type=int, default=0, help="tick after arrival when the program is bound")
    ap.add_argument("--node", default="sso_polar")
    ap.add_argument("--risk", type=float, default=100.0, help="collision risk %% of the node")
    ap.add_argument("--ticks", type=int, default=600)
    ap.add_argument("--trials", type=int, default=50)
    a = ap.parse_args()
    if a.fit:
        fit()
        return
    if a.mods:
        a.craft = "mods:" + a.mods
    if a.replay or not a.craft:
        replay()
        return
    prog = None
    if a.program:
        src = open(a.program).read()
        ns = {}
        step = _load(src.replace("def step_site(", "def step(", 1), a.program)
        prog = step
    c = craft(a.craft)
    if a.relay:
        c = dict(c, mass=c["mass"] + 0.9, base_draw=c["base_draw"] + 9.0, base_heat=c["base_heat"] + 7.0, cost=c["cost"] + 18000)
    if a.spares:
        c = dict(c, mass=c["mass"] + a.spares, cost=c["cost"] + a.spares * 3570.0)
    runs = [Orbit(c, a.node, prog, a.bind_at, seed=s, collision_risk=a.risk, leak_b_at=a.leak_b_at,
                   spares_t=a.spares, relay=a.relay, storms=a.storms, horizon=a.ticks, debris_t=a.debris).run(a.ticks) for s in range(a.trials)]
    alive = [r for r in runs if r.dead is None]
    one = runs[0]
    print("%s at %s, %s, %d ticks x %d trials" % (c["name"], a.node, "program " + os.path.basename(a.program) if prog else "NO program", a.ticks, a.trials))
    print("  mass %.1f t, parts cost $%.0fk" % (c["mass"], c["cost"] / 1e3))
    print("  power: gen %.0f kW avg, full draw %.0f kW, battery %.0f kWh | heat %.0f kW vs radiator %.0f kW" % (
        c["gen"] * SUNLIT.get(a.node, 0.66), c["base_draw"] + c["ind_draw"], c["battery"], c["base_heat"] + c["ind_heat"], c["reject"]))
    print("  survived all %d ticks: %d/%d | lowest power ratio %.2f | bus %.0f-%.0f K | final health %.2f" % (
        a.ticks, len(alive), len(runs), min(l["ratio"] for l in one.log), min(l["bus"] for l in one.log),
        max(l["bus"] for l in one.log), one.log[-1]["health"]))
    print("  debris %.1f t | strikes %d worst | brownout ticks %d worst" % (a.debris, max(r.hits for r in runs), max(r.brown_ticks for r in runs)))
    fh = sorted(r.log[-1]["health"] for r in runs)
    print("  health at the end: %.2f worst, %.2f median | repairs used %.1f%% of health, spares left %.2f t | storms %s" % (
        fh[0], fh[len(fh) // 2], sorted(r.repaired for r in runs)[len(runs) // 2], sorted(r.spares for r in runs)[len(runs) // 2],
        "%d per run" % len(one.storms) if a.storms else "off"))
    if not alive or len(alive) < len(runs):
        dead = sorted(r.dead for r in runs if r.dead is not None)
        print("  lost after %d-%d ticks (median %d)" % (dead[0], dead[-1], dead[len(dead) // 2]))
    if c["pflops"] or c["beam_mw"]:
        rev = sorted(r.revenue for r in runs)
        print("  income over the run: $%.0fk median = $%.0f per tick" % (rev[len(rev) // 2] / 1e3, rev[len(rev) // 2] / a.ticks))


if __name__ == "__main__":
    main()
