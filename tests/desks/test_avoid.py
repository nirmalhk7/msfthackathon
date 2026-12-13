import unittest
from pathlib import Path

from ground.lab import validate
from ground.programs import avoid


class CollisionAvoidance(unittest.TestCase):
    def command(self, **changes):
        sensors = dict(
            solar_gen_kw=80, nuclear_gen_kw=0, base_draw_kw=20,
            full_duty_draw_kw=100, bus_temp_k=290, sel_latched=False,
            collision_risk_pct=0, orbital_debris_t=0, in_conjunction=False,
        )
        return avoid.step_site(sensors | changes, {})

    def test_each_warning_alone_triggers_evasion(self):
        for warning in (
            dict(collision_risk_pct=0.01),
            dict(in_conjunction=True),
            dict(node_id="leo_return", orbital_debris_t=10.25),
            dict(node_id="sso_polar", orbital_debris_t=9.07),
        ):
            with self.subTest(warning=warning):
                self.assertIs(self.command(**warning).get("evade_conjunction"), True)

    def test_repeated_strikes_then_clear(self):
        for risk in (42.45, 46.78, 51.11, 55.44, 59.77, 64.10, 68.43):
            cmd = self.command(collision_risk_pct=risk)
            self.assertIs(cmd.get("evade_conjunction"), True)
            self.assertAlmostEqual(cmd["duty_cycle"], 0.6)
        self.assertIs(self.command().get("evade_conjunction"), False)

    def test_shedding_load_does_not_cancel_evasion(self):
        for fault in (dict(bus_temp_k=396), dict(sel_latched=True),
                      dict(has_active_fault=True), dict(solar_gen_kw=0)):
            with self.subTest(fault=fault):
                cmd = self.command(collision_risk_pct=38.31, **fault)
                self.assertIs(cmd.get("evade_conjunction"), True)
                self.assertEqual(cmd["duty_cycle"], 0)
                self.assertEqual(cmd["avionics_power_cycle"], "sel_latched" in fault)

    def test_standalone_vm_source(self):
        validate(Path(avoid.__file__).read_text(), "step_site")
