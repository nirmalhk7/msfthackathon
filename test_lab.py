import math
import unittest

from ground import lab, orbit


class Planner(unittest.TestCase):
    def test_corridor(self):
        port = {"lat_deg": 60.819, "min_azimuth_deg": -20, "max_azimuth_deg": 95}
        az, inc = orbit.azimuth(port, 51.64)
        self.assertAlmostEqual(az, 90)
        self.assertAlmostEqual(inc, 60.819)
        self.assertLess(orbit.azimuth(port, 97.6)[0], 0)

    def test_inclined(self):
        elements = {
            "a": 7000,
            "e": 0,
            "period_hours": 2,
            "inc_deg": 90,
            "lon_asc_node_deg": 0,
            "arg_periapsis_deg": 0,
            "mean_anomaly_0_deg": 0,
            "parent": "earth",
        }
        pos, vel = orbit.state(elements, 0.5)
        self.assertAlmostEqual(pos[2], 7000)
        self.assertAlmostEqual(vel[0], -6.10865238)

    def test_lambert(self):
        v, w = orbit.lambert((5000, 10000, 2100), (-14600, 2500, 7000), 3600, 398600)
        for a, b in zip(
            v + w, (-5.99249, 1.92536, 3.24564, -3.31246, -4.19662, -0.38529)
        ):
            self.assertAlmostEqual(a, b, places=4)

    def test_window(self):
        e = {
            "a": 7000,
            "e": 0,
            "period_hours": 4,
            "inc_deg": 0,
            "lon_asc_node_deg": 0,
            "arg_periapsis_deg": 0,
            "mean_anomaly_0_deg": 0,
            "parent": "earth",
        }
        result = orbit.best(e, e, [0], [1, 1.5], 7000**3 * (math.pi / 7200) ** 2)
        self.assertAlmostEqual(result["dv_kms"], 0)
        self.assertIn(result["tof_hours"], [1, 1.5])
        self.assertAlmostEqual(orbit.burn(0, 1, 1), math.sqrt(2) - 1)


class Local(unittest.TestCase):
    def test_vm(self):
        for code in [
            "return telem is None",
            "return open('x')",
            "while True: pass",
            "return lambda: 0",
            "return [0]*300",
            "return 1 << 2",
        ]:
            with self.assertRaises(ValueError):
                lab.validate("def step(telem, mem):\n    " + code, "step")
        for phase in [
            "ascent",
            "powered_descent",
            "booster_landing",
            "atmospheric_reentry",
            "orbital_docking",
            "site",
        ]:
            self.assertTrue(lab.source(phase))

    def test_seco(self):
        t = {
            "r_m": 6591000,
            "body_radius_m": 6371000,
            "body_mu_m3_s2": 3.986004418e14,
            "v_radial_ms": 0,
            "v_tangential_ms": 7776.7,
            "target_alt_m": 220000,
            "alt_m": 220000,
            "stage_fuel_t": 1,
            "dyn_pressure_pa": 0,
            "max_q_limit_pa": 52000,
        }
        self.assertEqual(lab.control("ascent", t)["throttle"], 0)
        t.update(r_m=6371000, alt_m=0, v_tangential_ms=200)
        self.assertEqual(lab.control("ascent", t)["throttle"], 1)

    def test_braking(self):
        t = {
            "v_radial_ms": -50,
            "v_rel_tangential_ms": 15,
            "mass_t": 10,
            "max_thrust_kn": 250,
            "local_g_ms2": 0.01,
            "alt_m": 30,
            "body_g_ms2": 0.01,
        }
        for phase in ["powered_descent", "booster_landing"]:
            cmd = lab.control(phase, t)
            self.assertGreater(cmd["pitch_deg"], 90)
            self.assertEqual(cmd["throttle"], 1)
        self.assertTrue(lab.control("powered_descent", t)["anchor_grapple"])

    def test_docking(self):
        cmd = lab.control(
            "orbital_docking",
            {
                "rel_x_m": 0,
                "rel_y_m": -50,
                "rel_vx_ms": 0,
                "rel_vy_ms": 0,
                "mean_motion_rad_s": 0.001,
                "max_rcs_accel_ms2": 0.45,
            },
        )
        self.assertGreater(cmd["thrust_y"], 0)
        self.assertLessEqual(cmd["thrust_y"], 1)

    def test_entry(self):
        self.assertGreater(
            lab.control("atmospheric_reentry", {"heat_flux_wm2": 300000, "g_load": 10})[
                "aoa_cmd_deg"
            ],
            0,
        )

    def test_orbit_step(self):
        x = lab.rk4(
            (7000000, 0, 0, math.sqrt(3.986004418e14 / 7000000)),
            3.986004418e14,
            6371000,
            0,
            lambda x: (0, 0),
        )
        self.assertAlmostEqual(x[0], 7000000)
        self.assertAlmostEqual(x[1], 0.0005390038)

    def test_bus(self):
        t = {
            "bus_temp_k": 400,
            "env_temp_k": 250,
            "heat_gen_kw": 2,
            "solar_gen_kw": 0,
            "nuclear_gen_kw": 0,
            "base_draw_kw": 1,
            "full_duty_draw_kw": 2,
            "sel_latched": False,
        }
        self.assertEqual(lab.control("site", t)["duty_cycle"], 0)
        self.assertLess(lab.thermal(t, {}, 100, 10, 10000, 250), 400)
        self.assertAlmostEqual(lab.zbo(90.2, 290.2, 1), 7.919, places=2)

    def test_ascent_run(self):
        result = lab.ascent(
            [{"dry_t": 10, "fuel_t": 100, "thrust_kn": 1800, "isp_s": 342, "eps": 12}],
            0,
            200,
            0,
            0,
            seed=1,
        )
        self.assertGreater(result["peak_q"], 0)
        self.assertFalse(result["orbit"])

    def test_pipeline(self):
        self.assertTrue(hasattr(lab, "pipeline"))
        stand, upload, bind = lab.pipeline("ascent", "rev1", "ship", "bp-1")
        self.assertEqual(stand["script"], upload["source"])
        self.assertEqual(stand["blueprint_id"], "bp-1")
        self.assertEqual(
            bind,
            {
                "kind": "bind_flight_software",
                "assembly_id": "ship",
                "phase": "ascent",
                "program_id": "rev1",
            },
        )
        stand, upload, bind = lab.pipeline("site", "rev2", "station")
        self.assertEqual(stand["code"], upload["source"])
        self.assertEqual(bind["kind"], "bind_site_autonomy")

    def test_dispersion(self):
        self.assertTrue(hasattr(lab, "sweep"))
        stages = [
            {"dry_t": 25, "fuel_t": 350, "thrust_kn": 7300, "isp_s": 378, "eps": 12},
            {"dry_t": 9, "fuel_t": 95, "thrust_kn": 1000, "isp_s": 455, "eps": 100},
        ]
        runs = lab.sweep([1, 2], stages, 12.85, 225, 65, 0)
        self.assertTrue(runs[1]["orbit"])
        self.assertNotEqual(runs[1]["peak_q"], runs[2]["peak_q"])
