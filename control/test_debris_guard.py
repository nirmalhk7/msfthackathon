"""Checks for control/debris_guard.py against the two recorded losses. Run: python3 control/test_debris_guard.py"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import debris_guard as G


class WearLaw(unittest.TestCase):
    def test_matches_both_flights(self):
        self.assertAlmostEqual(G.wear_per_tick(166.0), 0.030, delta=0.001)   # mission m1, game note said 166.0 t
        self.assertAlmostEqual(G.wear_per_tick(85.0), 0.016, delta=0.001)    # rocket 1, catalog said about 85 t

    def test_implied_debris_round_trip(self):
        self.assertAlmostEqual(G.implied_debris_t(0.030), 166.4, delta=0.5)


class Gate(unittest.TestCase):
    def test_blocks_dirty_orbits(self):
        for debris in (180.0, 31.0, 5.0):
            self.assertFalse(G.launch_gate(debris, 1900, 550.0, 440000.0)["go"], debris)

    def test_allows_clean_orbit(self):
        self.assertTrue(G.launch_gate(0.1, 1900, 550.0, 440000.0)["go"])

    def test_blocks_when_too_little_time(self):
        self.assertFalse(G.launch_gate(0.1, 300, 550.0, 440000.0)["go"])


class Decide(unittest.TestCase):
    sat = dict(assembly_id="s1", label="bnl-powersat-m1", node_id="sso_polar", power_ratio=1.0)

    def test_stage_is_scrapped(self):
        d = G.decide(dict(assembly_id="r1", label="bnl-lifter-m1", health=1.0, power_ratio=1.0), [])
        self.assertEqual(d["game_action"], {"kind": "scrap_assembly", "assembly_id": "r1"})

    def test_heavy_wear_repacks_at_once(self):
        d = G.decide(dict(self.sat, health=0.94), [dict(self.sat, health=0.97)])
        self.assertEqual(d["action"], "repack")
        self.assertEqual(d["game_action"]["kind"], "repack_assembly")

    def test_light_wear_stays(self):
        d = G.decide(dict(self.sat, health=0.9993), [dict(self.sat, health=0.9996)])
        self.assertEqual(d["action"], "stay")

    def test_known_node_debris_beats_waiting_for_a_drop(self):
        self.assertEqual(G.decide(dict(self.sat, health=1.0), [], node_debris_t=166.0)["action"], "repack")

    def test_repack_line(self):
        self.assertEqual(G.decide(dict(self.sat, health=0.60), [], node_debris_t=0.1)["action"], "repack")

    def test_too_late_under_half(self):
        d = G.decide(dict(self.sat, health=0.49), [], node_debris_t=166.0)
        self.assertEqual(d["action"], "too_late")
        self.assertIsNone(d["game_action"])

    def test_a_strike_is_not_read_as_wear(self):
        d = G.decide(dict(self.sat, health=0.85), [dict(self.sat, health=1.0)])
        self.assertEqual(d["action"], "watch")

    def test_kit_waits_for_a_clean_node(self):
        self.assertEqual(G.decide_kit("k1", 166.0)["action"], "keep_stowed")
        self.assertEqual(G.decide_kit("k1", 0.5)["game_action"], {"kind": "deploy_kit", "kit_id": "k1"})


@unittest.skipUnless(os.path.exists(G.DB), "shared database not present")
class Replay(unittest.TestCase):
    def test_mission_m1(self):
        first = G.replay(3437, 3492, verbose=False)
        self.assertEqual(first["asm-39854"]["action"], "scrap")
        sat = first["asm-39987"]
        self.assertEqual(sat["action"], "repack")
        self.assertLessEqual(sat["tick"], 3456)            # deployed 3454; the real repack attempt was 3484, refused
        self.assertGreaterEqual(sat["health"], 0.90)
        self.assertAlmostEqual(sat["debris_t"], 166.0, delta=2.0)

    def test_rocket_1(self):
        self.assertEqual(G.replay(1876, 1925, verbose=False)["asm_starter_lifter_1"]["action"], "scrap")


if __name__ == "__main__":
    unittest.main()
