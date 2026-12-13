import fcntl
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ground import telecom


class Market:
    def __init__(self):
        self.header = {
            "kind": "hello",
            "company_id": "co-36910",
            "stream_epoch": 10,
            "current_tick": 5000,
            "latest_seq": 4,
        }
        self.health = {
            "status": "ok",
            "paused": False,
            "tick": 5000,
            "tick_ms": 2500,
            "default_match_ticks": 10080,
            "world_id": "cislunar_nea",
        }
        self.score = {
            "company_id": "co-36910",
            "utility_revenue": 45482,
            "orbital_compute_revenue_usd": 0,
        }
        self.listings = [
            {
                "id": "L",
                "node_id": "earth_x",
                "company_id": "other",
                "description": "Dish $7/pass",
                "unit_price": 799,
                "service_kind": "launch_rideshare",
            }
        ]
        self.data = {
            "health": self.health,
            "event": {
                "date": "December 12, 2026",
                "default_match_ticks": 10080,
                "paused": False,
            },
            "company/whoami": {"company_id": "co-36910"},
            "p2p/listings": {"listings": self.listings},
            "p2p/contracts": {"contracts": []},
            "leaderboard": {
                "leaderboard": [
                    {"score": self.score},
                    {"score": {"company_id": "C", "orbital_compute_revenue_usd": 3}},
                ]
            },
            "comms": {"messages": []},
            "market/orderbook": {"orders": [], "recent_trades": []},
            "rfps": {
                "rfps": [],
                "consortiums": [],
                "public_utilities": [
                    {
                        "company_id": "R",
                        "assembly_id": "A",
                        "node_id": "leo_return",
                        "tariff": {"public_access": True, "relay_price_per_cmd": 25},
                    }
                ],
            },
            "company/stream?after_seq=0&limit=1000": {
                "company_id": "co-36910",
                "latest_seq": 4,
                "has_more": False,
                "packets": [
                    {
                        "seq": 3,
                        "tick": 5000,
                        "kind": "dm_received",
                        "data": {
                            "id": "M",
                            "sender_id": "C",
                            "recipient_id": "co-36910",
                            "body": "Need relay",
                            "topic": "help",
                        },
                    },
                    {
                        "seq": 4,
                        "tick": 5000,
                        "kind": "telemetry_pulse",
                        "data": {
                            "assemblies": [
                                {"assembly_id": "A1", "link_tier": "occluded_blackout"}
                            ]
                        },
                    },
                ],
            },
            "catalog": {
                "nodes": [],
                "earth_spaceports": [{"id": "earth_x", "lon_deg": 0}],
                "modules": [],
            },
        }

    def hello(self):
        return self.header

    def get(self, path):
        if not path.startswith("/v1/"):
            raise AssertionError(path)
        return {
            "tick": self.health["tick"],
            "current_tick": self.health["tick"],
            **self.data[path[4:]],
        }


class Telecom(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.market = Market()

    def cycle(self):
        return telecom.run(self.market, self.root)

    def test_replay_and_ground_exclusion(self):
        self.cycle()
        self.cycle()
        self.market.score["utility_revenue"] += 100
        self.market.health["tick"] = 5025
        self.market.header["current_tick"] = 5025
        self.market.listings[0]["description"] = "dish $9 per pass"
        report = self.cycle()
        self.assertEqual(report["finance"]["net"], 0)
        self.assertEqual(report["pricing"]["shared_utility_per_tick"], 4)
        self.assertEqual(report["pricing"]["changes"]["L"], [7, 9])
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            self.assertEqual(db.execute("select count(*) from cycles").fetchone()[0], 2)
            self.assertEqual(
                db.execute("select count(*) from packets").fetchone()[0], 2
            )
        self.assertEqual(json.loads((self.root / "dashboard.json").read_text()), report)

    def test_market_and_health(self):
        report = self.cycle()
        self.assertEqual(report["tariffs"], {"L": 7, "A": 25})
        self.assertEqual(report["gaps"], ["A1"])
        self.assertIn("C", report["customers"]["compute"])
        self.assertIn("C", report["customers"]["drafts"])
        self.assertIsNone(report["negotiations"]["floor"])
        self.assertEqual(report["expansion"]["dish"]["min_sales"], 35715)

    def test_guard_and_latched_stop(self):
        self.market.health["paused"] = True
        self.assertEqual(self.cycle()["status"], "paused")
        self.market.health["paused"] = False
        self.market.data["company/whoami"]["company_id"] = "foreign"
        self.assertEqual(self.cycle()["status"], "blocked")
        self.market.data["company/whoami"]["company_id"] = "co-36910"
        self.market.header["stream_epoch"] = 11
        self.assertEqual(self.cycle()["status"], "stop")
        self.market.header["stream_epoch"] = 10
        self.assertEqual(self.cycle()["status"], "stop")

    def test_end(self):
        self.market.health["tick"] = 10080
        self.assertEqual(self.cycle()["status"], "stop")

    def test_overlap(self):
        with (self.root / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.cycle()["status"], "busy")

    def test_interruption(self):
        del self.market.data["rfps"]
        with self.assertRaises(KeyError):
            self.cycle()
        self.market = Market()
        self.assertEqual(self.cycle()["finance"]["net"], 0)

    def test_geometry_and_fee_ceiling(self):
        dishes = [
            {"lon": 0, "price": 5, "id": "a"},
            {"lon": 180, "price": 10, "id": "b"},
        ]
        self.assertEqual(telecom.routes(dishes, 0, 118, 10), ["a", "b"])
        self.assertEqual(telecom.routes(dishes, 1, 0, 9), [])

    def test_all_costs_and_horizon(self):
        costs = {
            "build": 100,
            "launch": 20,
            "qualification": 10,
            "maintenance": 10,
            "failure": 20,
        }
        case = telecom.project(costs, 10, 12, 1, 1, 2, 4)
        self.assertEqual(
            (
                case["min_sales"],
                case["payback_ticks"],
                case["customers"],
                case["cash_delta"],
            ),
            (16, 8, 5, 40),
        )
        self.assertTrue(case["clears_markup"])
        self.assertFalse(telecom.project(costs, 10, 11, 1, 1, 2, 4)["clears_markup"])
        self.assertIsNone(
            telecom.project({"build": 100}, 10, 12, 1, 1, 2, 4)["clears_markup"]
        )

    def test_private_terms(self):
        self.assertEqual(telecom.terms(10, 2, 3, 5, 5, 30, 40, 50)["floor"], 26)
        self.assertIsNone(telecom.terms(10, 2, 3, 5, 5, 30, None, 50)["floor"])

    def test_cash_records(self):
        rows = [
            ("relay", 5000, "C", 2),
            ("capex", -2000, None, None),
            ("expense", -100, None, None),
        ]
        report = telecom.finance(rows, 10, 2500)
        self.assertEqual(
            (report["net"], report["commands"], report["per_minute"], report["roi"]),
            (29, 2, 120, 1.45),
        )
        self.assertIsNone(report["passes"])

    def test_design_rejects_inadequate_cooling(self):
        parts = {
            k: {
                "power_gen_kw": 10,
                "power_draw_kw": 1,
                "heat_reject_kw": 0,
                "heat_gen_kw": 1,
                "storage_kwh": 0,
                "mass_t": 1,
                "import_cost": 100,
                "slot_capacity": 8,
            }
            for k in (
                "frame_orbital",
                "comms_relay",
                "battery_bank",
                "solar_array",
                "radiator",
                "solar_power_transmitter",
                "compute_cluster",
            )
        }
        self.assertFalse(telecom.designs(parts, 1)["relay"]["feasible"])
        parts["radiator"]["heat_reject_kw"] = 9
        design = telecom.designs(parts, 0.93)["relay"]
        self.assertTrue(design["feasible"])
        self.assertEqual(design["build"], 465)
        self.assertTrue(design["evades"])
        self.assertFalse(design["qualified"])

    def test_experiment_confounded_by_traffic(self):
        baseline = {"ticks": 50, "visible": 32, "traffic": 100, "net": 400, "price": 10}
        trial = baseline | {"net": 350, "price": 11}
        self.assertEqual(telecom.compare(baseline, trial), 10)
        self.assertIsNone(telecom.compare(baseline, trial | {"traffic": 90}))

    def test_stream_restart_with_continuous_company_history(self):
        self.market.header.update(stream_epoch=11, latest_seq=5657)
        stream = self.market.data["company/stream?after_seq=0&limit=1000"]
        stream.update(latest_seq=5657)
        self.market.score.update(name="BnL Corp.", utility_revenue=46157.44)
        self.assertEqual(self.cycle()["status"], "observe")

    def test_goal_stop(self):
        self.cycle()
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            db.execute(
                "insert into cash values('confirmed',5001,'relay1','relay',5000000000,'C',1)"
            )
        self.market.health["tick"] = 5001
        self.market.header["current_tick"] = 5001
        self.assertEqual(self.cycle()["status"], "stop")

    def test_only_allocated_completed_inbound_license_counts_once(self):
        self.cycle()
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            self.assertTrue(
                db.execute(
                    "select count(*) from sqlite_master where name='allocations'"
                ).fetchone()[0]
            )
            db.execute("insert into allocations values('software_license','S',5001)")
        paid = {
            "id": "deal",
            "proposer_id": "C",
            "counterparty_id": "co-36910",
            "status": "completed",
            "created_tick": 5001,
            "payment": 50.20,
            "terms": {"kind": "software_license", "program_id": "S"},
        }
        self.market.data["p2p/contracts"]["contracts"] = [
            paid,
            paid | {"id": "pending", "status": "proposed"},
            paid
            | {"id": "other", "terms": {"kind": "software_license", "program_id": "Z"}},
            paid | {"id": "out", "counterparty_id": "C", "proposer_id": "co-36910"},
        ]
        for tick in (5010, 5020):
            self.market.health["tick"] = self.market.header["current_tick"] = tick
            result = self.cycle()
            self.assertEqual(result["finance"]["net"], 50.2)
            self.assertEqual(result["asset_net"], {"S": 50.2})

    def test_dashboard_and_rate_change(self):
        self.cycle()
        self.market.health["tick"] = self.market.header["current_tick"] = 5025
        self.market.listings[0].update(id="new", description="dish $6/pass")
        self.market.score["orbital_compute_revenue_usd"] = 10
        report = self.cycle()
        self.assertTrue((self.root / "dashboard.md").exists())
        self.assertEqual(
            report["pricing"]["station_changes"], {"other/earth_x": [7, 6]}
        )

    def test_match_reset_same_epoch(self):
        self.cycle()
        self.market.health["tick"] = self.market.header["current_tick"] = 4999
        self.market.header["latest_seq"] = 1
        self.assertEqual(self.cycle()["status"], "stop")

    def test_early_finish(self):
        self.market.health["status"] = "finished"
        self.assertEqual(self.cycle()["status"], "stop")

    def test_ads_are_not_buyers(self):
        self.market.data["comms"]["messages"] = [
            {"sender_id": "vendor", "id": "ad", "body": "Public relay $25"}
        ]
        self.assertNotIn("vendor", self.cycle()["customers"]["drafts"])

    def test_controlled_window_and_airtime(self):
        self.cycle()
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            self.assertTrue(
                db.execute(
                    "select count(*) from sqlite_master where name='experiments'"
                ).fetchone()[0]
            )
            db.execute(
                "insert into experiments values('relay1',?,?,?,?,?)",
                (5000, 25, 15, 100, 10),
            )
            db.execute(
                "insert into experiments values('relay1',?,?,?,?,?)",
                (5025, 25, 15, 100, 11),
            )
            db.execute(
                "insert into cash values('paid',5002,'relay1','relay',2000,'C',2)"
            )
            db.execute(
                "insert into cash values('paid2',5030,'relay1','relay',1100,'C',1)"
            )
        self.market.health["tick"] = self.market.header["current_tick"] = 5050
        report = self.cycle()
        self.assertEqual(report["pricing"]["experiment"]["preferred"], 10)
        self.assertEqual(report["pricing"]["experiment"]["trial"]["units"], 1)

    def test_vendor_call_to_action_does_not_establish_demand(self):
        self.market.data["comms"]["messages"] = [
            {
                "sender_id": "vendor",
                "id": "ad",
                "body": "Public dish. DM what you need + qty.",
            },
            {"sender_id": "buyer", "id": "request", "body": "We need a lunar relay."},
        ]
        self.assertEqual(set(self.cycle()["customers"]["drafts"]), {"buyer", "C"})

    def test_direct_comms_and_company_wide_bid_windows(self):
        base = {
            "id": "lunar",
            "kind": "comms_coverage",
            "target_node": "farside_relay",
            "release_tick": 4900,
            "bid_deadline_tick": 5050,
            "deadline_tick": 5300,
            "sustain_ticks": 240,
            "min_bandwidth": 100,
            "payout": 260000,
            "bid_count": 0,
            "my_bid": None,
            "awarded_bidders": {},
            "winners": [],
            "auction_mode": "reverse_auction",
        }
        self.market.data["rfps"]["rfps"] = [
            base,
            base | {"id": "closed", "bid_deadline_tick": 5000},
            base | {"id": "soon", "release_tick": 5010},
            base | {"id": "ours", "my_bid": {"ask_payout": 200000}},
            base | {"id": "won", "awarded_bidders": {"other": 200000}},
            base | {"id": "late", "deadline_tick": 5250},
            base
            | {"id": "freight", "kind": "commodity_delivery", "sustain_ticks": None},
        ]
        report = self.cycle()
        self.assertEqual(
            [r["id"] for r in report["negotiations"]["relay_rfps"]], ["lunar"]
        )
        watch = report["rfp_watch"]
        self.assertEqual(watch["open"], ["freight", "lunar"])
        self.assertEqual(watch["upcoming"], ["soon"])
        row = watch["details"]["lunar"]
        self.assertEqual(
            (
                row["ticks_to_bid"],
                row["deployment_slack"],
                row["minimum_ask"],
                row["max_bond"],
                row["max_cost"],
            ),
            (50, 10, 91000, 26000, 208000),
        )
        self.assertIsNone(row["profit"])
        self.assertEqual(watch["details"]["late"]["status"], "insufficient time")
        self.assertEqual(report["finance"]["net"], 0)

    def test_rfp_verified_profit_floor_and_duplicate_signal(self):
        base = {
            "id": "leo",
            "kind": "comms_coverage",
            "target_node": "leo_return",
            "release_tick": 4900,
            "bid_deadline_tick": 5050,
            "deadline_tick": 5300,
            "sustain_ticks": 180,
            "min_bandwidth": 120,
            "payout": 225000,
            "bid_count": 1,
            "my_bid": None,
            "awarded_bidders": {},
            "winners": [],
            "auction_mode": "reverse_auction",
        }
        self.market.data["rfps"]["rfps"] = [base]
        report = self.cycle()
        self.assertEqual(report.get("new_rfps"), ["leo"])
        self.market.health["tick"] = self.market.header["current_tick"] = 5001
        self.assertEqual(self.cycle()["new_rfps"], [])
        self.assertEqual(telecom.bid_range(225000, 160000), (200000, 225000))
        self.assertIsNone(telecom.bid_range(225000, 180001))

    def test_quote_screen_excludes_wrong_destination_and_keeps_costs_unknown(self):
        self.assertTrue(hasattr(telecom, "rfp_watch"))
        row = {
            "id": "leo",
            "kind": "comms_coverage",
            "target_node": "leo_return",
            "release_tick": 4900,
            "bid_deadline_tick": 5050,
            "deadline_tick": 5300,
            "sustain_ticks": 180,
            "min_bandwidth": 120,
            "payout": 225000,
            "bid_count": 1,
            "my_bid": None,
            "awarded_bidders": {},
            "winners": [],
            "auction_mode": "reverse_auction",
        }
        design = {
            "build": 85560,
            "rideshares": [
                {"destination": "other", "freight": 1},
                {"destination": "leo_return", "freight": 110825},
            ],
        }
        offer = telecom.rfp_watch([row], 5000, 10080, design)["details"]["leo"]
        self.assertEqual(offer["dedicated_cost_floor"], 196385)
        self.assertEqual(offer["remaining_cost_budget"], -16385)
        self.assertIsNone(offer["profit"])

    def test_compute_quote_steps_down_only_after_unsold_window(self):
        self.assertTrue(hasattr(telecom, "compute_quote"))
        initial = telecom.compute_quote(0, False)
        self.assertEqual(initial["unit_price"], 75)
        self.assertEqual(initial["service_kind"], "survey_intel")
        self.assertEqual(telecom.compute_quote(99, False), initial)
        self.assertEqual(telecom.compute_quote(100, False)["unit_price"], 50)
        self.assertIsNone(telecom.compute_quote(100, True))
        self.assertIsNone(telecom.compute_quote(100, None))

    def test_compute_pass_estimate(self):
        self.assertTrue(hasattr(telecom, "compute_pass"))
        self.assertEqual(telecom.compute_pass(1, False), (375, 0.3125))
        self.assertEqual(telecom.compute_pass(1, True), (506.25, 0.421875))
        self.assertEqual(telecom.compute_pass(0.01, False), (500000, 4.5))

    def test_quote_fits_live_listing_limit(self):
        for ticks in (0, 100):
            self.assertLessEqual(
                len(telecom.compute_quote(ticks, False)["description"]), 156
            )
