"""Checks for flight/guardian_fdir.py, run under the same VM emulation as the sims.
Run: python3 flight/test_guardian_fdir.py"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "physics"))
import exact_sim as E

SRC = open(os.path.join(ROOT, "flight", "guardian_fdir.py")).read().replace("def step_site(", "def step(", 1)
BIG = dict(solar_gen_kw=390.0, base_draw_kw=6.0, full_duty_draw_kw=18.0, heat_gen_kw=73.0, heat_reject_kw=222.0,
           bus_temp_k=295.0, battery_pct=100.0, last_power_ratio=1.0, loop_a_kpa=240.0, loop_b_kpa=240.0, health=1.0)
SMALL = dict(solar_gen_kw=4.5, base_draw_kw=1.0, full_duty_draw_kw=1.0, bus_temp_k=285.0, battery_pct=100.0,
             last_power_ratio=1.0, loop_a_kpa=240.0, loop_b_kpa=240.0, health=0.9)


def run(rows):
    step, mem, out = E.load_step(SRC, "guardian_fdir"), {}, None
    for r in rows:
        out = step(dict(r), mem)
    return out, mem


class Fdir(unittest.TestCase):
    def test_passes_the_vm_lint(self):
        self.assertEqual(E.lint(SRC), [])

    def test_no_sensors_at_all(self):
        cmd, _ = run([{}])
        self.assertTrue(cmd["evade_conjunction"])
        self.assertTrue(0.0 <= cmd["duty_cycle"] <= 1.0)
        self.assertFalse(cmd["auto_repair"])
        self.assertEqual(cmd["cryocooler_kw"], 0.0)

    def test_small_craft_never_repairs(self):        # what browned out the m1 spent stage
        self.assertFalse(run([SMALL] * 5)[0]["auto_repair"])

    def test_big_craft_repairs_only_with_spare_power(self):
        self.assertTrue(run([dict(BIG, health=0.9)] * 2)[0]["auto_repair"])
        self.assertFalse(run([dict(BIG, health=0.9, solar_gen_kw=30.0)] * 2)[0]["auto_repair"])

    def test_brownout_goes_safe_then_recovers_slowly(self):
        cmd, mem = run([BIG, dict(BIG, last_power_ratio=0.6), dict(BIG, last_power_ratio=0.6)])
        self.assertEqual(mem["mode"], "SAFE")
        self.assertEqual(cmd["duty_cycle"], 0.0)
        cmd, mem = run([BIG, dict(BIG, last_power_ratio=0.6), dict(BIG, last_power_ratio=0.6), BIG])
        self.assertEqual(mem["mode"], "SAFE")          # one clean tick is not enough

    def test_leaking_loop_is_left_and_not_returned_to(self):
        cmd, mem = run([BIG, dict(BIG, loop_a_kpa=200.0), dict(BIG, loop_a_kpa=240.0)])
        self.assertEqual(cmd["coolant_loop"], "loop_b")

    def test_both_loops_gone_is_safe_mode(self):
        cmd, mem = run([dict(BIG, loop_a_kpa=50.0, loop_b_kpa=60.0)])
        self.assertEqual(cmd["coolant_loop"], "dual")
        self.assertEqual(cmd["duty_cycle"], 0.0)

    def test_storm_scrubs_and_pauses_repair_but_keeps_earning(self):
        cmd, mem = run([dict(BIG, health=0.9, flare_active=True)] * 2)
        self.assertTrue(cmd["edac_scrub"])
        self.assertFalse(cmd["auto_repair"])
        self.assertEqual(cmd["duty_cycle"], 1.0)

    def test_missing_generation_sensor_does_not_stop_production(self):
        row = dict(BIG); row.pop("solar_gen_kw")
        self.assertEqual(run([row] * 3)[0]["duty_cycle"], 1.0)
        self.assertEqual(run([row, dict(row, last_power_ratio=0.7)])[0]["duty_cycle"], 0.5)

    def test_payload_fits_the_power_available(self):
        cmd, _ = run([dict(BIG, solar_gen_kw=100.0, full_duty_draw_kw=186.0)])
        self.assertLess(cmd["duty_cycle"], 0.6)        # (0.9 * 100 - 6) / 180

    def test_hot_craft_is_throttled_to_what_the_radiator_can_shed(self):
        cmd, _ = run([dict(BIG, heat_gen_kw=193.0, heat_reject_kw=210.0, bus_temp_k=330.0)])
        self.assertTrue(0.5 < cmd["duty_cycle"] < 1.0)


if __name__ == "__main__":
    unittest.main()
