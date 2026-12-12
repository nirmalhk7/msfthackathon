"""Score a local ascent simulator against our real (paid) test-stand runs.

Usage:  python3 physics/check_sim.py [module:function]     (default physics.ascent_sim:simulate)

The function gets (script_path, azimuth_deg, wind_shear_ms) and returns a dict with
"outcome", "apo_km", "peri_km", "propellant_remaining_t" and "trace": a list of
{"t_s", "alt_m", "speed_ms", "mass_t"} rows (any spacing; rows are matched on t_s).
Fixtures: physics/fixtures/teststand_runs.json (flight/ascent.py, runs 2 and 3).
Exit code 0 = the sim matches the game well enough to tune flight code on it for free.
"""
import hashlib
import importlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
SCRIPT = os.path.join(ROOT, "flight", "ascent.py")

# Loose margins over our own sim's error here (trace 1.2%, apo 8 km, fuel 0.2 t); game dispersion RNG unknown.
TOL_TRACE = 0.05        # relative error on alt/speed/mass at matched times before SECO
TOL_PERI_KM = 10.0
TOL_APO_KM = 40.0
TOL_FUEL_T = 3.0


def check(sim):
    runs = json.load(open(os.path.join(ROOT, "physics", "fixtures", "teststand_runs.json")))
    sha = hashlib.sha256(open(SCRIPT).read().encode()).hexdigest()
    fails = []
    for run in runs:
        if run["script_sha256"] != sha:
            print("note: flight/ascent.py changed since run %d; outcome checks still apply" % run["run"])
        res = sim(SCRIPT, run["launch_azimuth_deg"], run["wind_shear_ms"])
        name = "run %d (wind %.1f m/s)" % (run["run"], run["wind_shear_ms"])
        rows = {round(r["t_s"], 1): r for r in res.get("trace", [])}
        worst = 0.0
        for real in run["trace"]:
            mine = rows.get(round(real["t_s"], 1))
            if mine is None or real["throttle"] == 0.0 or real["t_s"] < 15:
                continue
            for k in ("alt_m", "speed_ms", "mass_t"):
                worst = max(worst, abs(mine[k] - real[k]) / max(abs(real[k]), 1.0))
        checks = [
            ("outcome", res["outcome"] == run["outcome"], "%s vs real %s" % (res["outcome"], run["outcome"])),
            ("trace", worst <= TOL_TRACE and rows, "worst error %.1f%% (limit %.0f%%)" % (worst * 100, TOL_TRACE * 100)),
            ("peri", abs(res["peri_km"] - run["peri_km"]) <= TOL_PERI_KM, "%.1f vs %.1f km" % (res["peri_km"], run["peri_km"])),
            ("apo", abs(res["apo_km"] - run["apo_km"]) <= TOL_APO_KM, "%.1f vs %.1f km" % (res["apo_km"], run["apo_km"])),
            ("fuel", abs(res["propellant_remaining_t"] - run["propellant_remaining_t"]) <= TOL_FUEL_T,
             "%.1f vs %.1f t" % (res["propellant_remaining_t"], run["propellant_remaining_t"])),
        ]
        for what, ok, detail in checks:
            print("%-22s %-7s %-4s %s" % (name, what, "ok" if ok else "FAIL", detail))
            if not ok:
                fails.append((name, what))
    return fails


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "physics.ascent_sim:simulate"
    mod, fn = target.split(":")
    fails = check(getattr(importlib.import_module(mod), fn))
    print("PASS" if not fails else "FAIL: %d checks" % len(fails))
    sys.exit(1 if fails else 0)
