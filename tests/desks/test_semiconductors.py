import fcntl
import sqlite3
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

CHIP = "zero_g_semiconductors"
US = "co-36910"


class Desk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "chips.sqlite"

    def desk(self):
        self.assertIsNotNone(find_spec("ground.semiconductors"), "No chip desk")
        from ground import semiconductors

        return semiconductors

    def test_markup_counts_every_cost_and_rejects_unknown_freight(self):
        desk = self.desk()
        costs = {
            "materials": 20,
            "inbound": 10,
            "manufacturing": 10,
            "cooling": 10,
            "infrastructure": 10,
            "delivery": 10,
            "fees": 10,
        }
        self.assertTrue(desk.quote(100, costs)["qualifies"])
        self.assertFalse(desk.quote(99.99, costs)["qualifies"])
        costs["delivery"] = None
        self.assertIsNone(desk.quote(200, costs)["minimum"])

    def test_export_integrates_own_supply(self):
        export = self.desk().export
        self.assertAlmostEqual(export(100, 1, 0, 0.65), 69.314718, places=5)
        self.assertLess(export(100, 1, 1, 0.65), 50)

    def test_production_requires_quiet_powered_orbit_and_recovers(self):
        self.assertIsNotNone(find_spec("ground.programs.chips"), "No chip program")
        from ground.programs.chips import step_site

        t = {
            "solar_gen_kw": 60,
            "nuclear_gen_kw": 0,
            "base_draw_kw": 10,
            "full_duty_draw_kw": 100,
            "bus_temp_k": 300,
            "sel_latched": False,
            "in_transit": False,
            "in_conjunction": False,
            "orbital_debris_t": 0,
            "collision_risk_pct": 0,
            "has_active_fault": False,
            "inv_refined_rare": 0.35,
            "inv_silicon": 0.9,
            "heat_reject_kw": 100,
            "heat_gen_kw": 50,
            "node_id": "venus_orbit",
        }
        mem = {}
        for change in [
            {"in_transit": True},
            {"sel_latched": True},
            {"bus_temp_k": 355},
            {"orbital_debris_t": 1},
            {"inv_silicon": 0.89},
            {"has_active_fault": True},
            {"in_conjunction": True},
            {"heat_reject_kw": 0},
            {"solar_gen_kw": 0},
            {"node_id": "earth_saxavord"},
        ]:
            r = step_site(t | change, mem)
            self.assertFalse(r["enabled"], change)
            if "sel_latched" in change:
                self.assertTrue(r["avionics_power_cycle"])
            if "orbital_debris_t" in change:
                self.assertTrue(r["evade_conjunction"])
        r = step_site(t, mem)
        self.assertEqual(r["recipe"], "fabricate_zero_g_semiconductors")
        self.assertEqual(r["duty_cycle"], 0.5)

    def test_receipts_are_atomic_deduplicated_and_internal_sales_excluded(self):
        desk = self.desk()
        with sqlite3.connect(":memory:") as db:
            desk.record(db, "a", "expense", 100)
            desk.record(db, "a", "expense", 100)
            desk.record(db, "b", "production", 0.55, CHIP)
            desk.record(db, "c", "sale", 400, CHIP, US, 0.55)
            self.assertEqual(desk.accounts(db)["realized_profit"], -100)
            self.assertEqual(desk.accounts(db)["inventory"][CHIP], 0.55)
            desk.record(db, "d", "sale", 200, CHIP, "customer", 0.25)
            a = desk.accounts(db)
            self.assertAlmostEqual(a["inventory"][CHIP], 0.3)
            self.assertEqual(a["realized_profit"], 100)
            self.assertEqual(a["customers"], ["customer"])
            self.assertEqual(a["roi"], 1)
            with self.assertRaises(ValueError):
                desk.record(db, "a", "expense", 200)

    def test_isolated_market_routes_and_ledger(self):
        desk = self.desk()
        api = Market()
        r = desk.cycle(api, self.path)
        self.assertEqual(r["accounts"]["realized_profit"], 0)
        self.assertEqual(r["budget"], 0)
        self.assertEqual(r["factory"]["cost"], 102300)
        self.assertEqual(r["factory"]["tonnes"], 9.05)
        self.assertEqual(r["quiet"], ["venus_orbit"])
        self.assertEqual(r["sources"]["venus_orbit"]["materials"], 125.625)
        self.assertEqual(r["bids"][0]["company_id"], "buyer")
        self.assertEqual(len(r["bids"]), 1)
        self.assertEqual(r["leads"][0]["id"], "request")
        self.assertEqual(r["routes"][0]["minimum"], None)
        self.assertEqual(r["arbitrage"][0]["net"], 98.5)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        desk.cycle(api, self.path)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("select count(*) from cycles").fetchone()[0], 1)
        api.health["tick"] -= 1
        self.assertEqual(desk.cycle(api, self.path)["status"], "stop")
        api.health["tick"] += 2
        self.assertEqual(desk.cycle(api, self.path)["status"], "stop")

    def test_interrupt_and_lock(self):
        desk = self.desk()
        api = Market()
        with self.path.with_suffix(".lock").open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(desk.cycle(api, self.path)["status"], "busy")
        book = api.data.pop("market/orderbook")
        with self.assertRaises(KeyError):
            desk.cycle(api, self.path)
        api.data["market/orderbook"] = book
        self.assertEqual(desk.cycle(api, self.path)["status"], "read-only")

    def test_stop_on_wrong_company_world_event_end_or_target(self):
        desk = self.desk()
        for i, (key, change) in enumerate(
            [
                ("company/whoami", {"company_id": "other"}),
                ("health", {"world_id": "other"}),
                ("event", {"date": "another"}),
                ("health", {"tick": 10080}),
                ("health", {"paused": True}),
            ]
        ):
            api = Market()
            api.data[key].update(change)
            self.assertEqual(
                desk.cycle(api, self.path.with_suffix(f".{i}"))["status"],
                "paused" if i == 4 else "stop",
            )
        api = Market()
        desk.cycle(api, self.path)
        with sqlite3.connect(self.path) as db:
            desk.record(db, "p", "sale", 50000000, "license", "buyer")
        self.assertEqual(desk.cycle(api, self.path)["status"], "stop")

    def test_rule_drift_blocks_projection(self):
        api = Market()
        api.data["catalog"]["recipes"][0]["inputs"]["silicon"] = 2
        self.assertEqual(self.desk().cycle(api, self.path)["status"], "hold")

    def test_backfill_and_repeat_demand_never_credit_internal_leads(self):
        with sqlite3.connect(self.path.parent / "bnlrareearths.sqlite") as d:
            d.executescript("""
            CREATE TABLE owner(company TEXT);
            INSERT INTO owner VALUES ('co-36910');
            CREATE TABLE runs(id INTEGER,epoch INTEGER);
            INSERT INTO runs VALUES (1,9),(2,10);
            CREATE TABLE packets(run INTEGER,seq INTEGER,tick INTEGER,kind TEXT,raw TEXT);
            INSERT INTO packets VALUES
            (1,5160,4470,'dm_received','{"data":{"sender_id":"wrong","id":"y","body":"need chips"}}'),
            (2,5161,4477,'dm_received','{"data":{"sender_id":"buyer","id":"x","body":"Need chips"}}');
            """)
        api = Market()
        api.data["market/orderbook"]["orders"].append(
            api.data["market/orderbook"]["orders"][3] | {"company_id": "co-40217"}
        )
        r = self.desk().cycle(api, self.path)
        self.assertEqual(len(r["leads"]), 2)
        self.assertEqual(len(r["bids"]), 1)
        self.assertEqual(r["repeat_inquiries"], ["buyer"])
        self.assertEqual(r["accounts"]["customers"], [])

    def test_quote_for_local_distribution_and_partial_order(self):
        api = Market()
        book = api.data["market/orderbook"]
        book["orders"].append(book["orders"][0] | {"commodity": CHIP, "id": "chips"})
        book["orders"][3]["remaining_qty"] = 0.25
        r = self.desk().cycle(api, self.path)
        self.assertEqual(r["routes"][0]["gross"], 50)
        self.assertEqual(r["distribution"][0]["minimum_per_t"], 126.42)
        self.assertEqual(r["distribution"][0]["tonnes"], 0.25)
        self.assertFalse(r["distribution"][0]["executable"])

    def test_new_epoch_stops_even_when_tick_increases(self):
        api = Market()
        api.epoch = 11
        self.assertEqual(self.desk().cycle(api, self.path)["status"], "stop")

    def test_private_dashboard_and_cost_ceiling(self):
        r = self.desk().cycle(Market(), self.path)
        self.assertEqual(r["status"], "read-only")
        self.assertEqual(r["routes"][0]["ceiling_ex_fees"], 87.45)
        self.assertEqual(r["scenarios"][0]["landed"], 125.625)
        self.assertFalse(r["scenarios"][0]["qualifies"])
        self.assertIn("50,000,000", self.path.with_suffix(".md").read_text())
        self.assertEqual(self.path.with_suffix(".md").stat().st_mode & 0o777, 0o600)


class Market:
    epoch = 10

    def hello(self):
        return {
            "kind": "hello",
            "company_id": US,
            "current_tick": 4500,
            "latest_seq": 5200,
            "stream_epoch": self.epoch,
        }

    def __init__(self):
        self.health = {
            "world_id": "cislunar_nea",
            "tick": 4500,
            "default_match_ticks": 10080,
            "paused": False,
            "status": "ok",
            "tick_ms": 2500,
        }
        modules = [
            {
                "kind": k,
                "import_cost": c,
                "mass_t": m,
                "power_draw_kw": d,
                "power_gen_kw": g,
                "heat_gen_kw": h,
                "heat_reject_kw": r,
                "slot_capacity": 8,
                "max_payload_mass_t": 32,
            }
            for k, c, m, d, g, h, r in [
                ("frame_orbital", 34000, 3, 4, 0, 3, 6),
                ("shipyard_core", 52000, 4.2, 24, 0, 22, 10),
                ("solar_array", 15000, 0.85, 0, 120, 4, 0),
                ("radiator", 9000, 1, 1.5, 0, 0, 180),
            ]
        ]
        order = {
            "side": "sell",
            "limit_price": 100,
            "remaining_qty": 1,
            "node_id": "venus_orbit",
            "commodity": "silicon",
            "company_id": "seller",
            "expires_tick": 5000,
            "id": "a",
        }
        bid = order | {
            "side": "buy",
            "company_id": "buyer",
            "limit_price": 200,
            "id": "b",
        }
        self.data = {
            "health": self.health,
            "company/whoami": {
                "company_id": US,
                "name": "BnL Corp.",
                "home_spaceport_id": "earth_saxavord",
                "cash_usd": 1000,
                "net_economic_value": 2000,
                "tick": 4500,
                "stream_latest_seq": 5200,
            },
            "event": {
                "date": "December 12, 2026",
                "title": "SPACE RACE",
                "default_match_ticks": 10080,
            },
            "schema": {"version": "18.4.0"},
            "catalog": {
                "tick": 4500,
                "meta": {"id": "cislunar_nea"},
                "modules": modules,
                "earth_spaceports": [
                    {"id": "earth_saxavord", "manufacturing_cost_mult": 0.93}
                ],
                "recipes": [
                    {
                        "id": "fabricate_zero_g_semiconductors",
                        "inputs": {"refined_rare": 0.35, "silicon": 0.9},
                        "outputs": {CHIP: 0.55},
                        "required_module": "shipyard_core",
                        "vibration_sensitive": True,
                        "energy_multiplier": 1.35,
                        "heat_multiplier": 1.25,
                    }
                ],
                "nodes": [
                    {
                        "kind": "orbital",
                        "id": "venus_orbit",
                        "gravity_ms2": 0,
                        "orbital_debris_t": 0,
                        "collision_risk_pct": 0,
                        "solar_flux": 1.7,
                    }
                ],
                "spot_prices_earth": {
                    CHIP: 137700,
                    "silicon": 1800,
                    "refined_rare": 58500,
                },
                "economy": {
                    "market": {
                        "base_prices": {CHIP: 34000},
                        "earth_price_multipliers": {CHIP: 4.05},
                        "bid_ask_spread": 0.14,
                    }
                },
            },
            "market/orderbook": {
                "tick": 4500,
                "clearing_fee_bps": 50,
                "recent_trades": [],
                "orders": [
                    order,
                    order | {"commodity": "refined_rare", "id": "r"},
                    bid,
                    bid | {"commodity": CHIP},
                    bid | {"commodity": CHIP, "company_id": US},
                    bid | {"commodity": CHIP, "expires_tick": 4499},
                ],
                "macro_economy": {
                    "sectors": {
                        "zero_g_manufacturing": {
                            "tick_world_supply": 0,
                            "demand_capacity": 100,
                            "saturation_ratio": 0,
                        }
                    }
                },
            },
            "rfps": {"public_utilities": [], "rfps": []},
            "p2p/listings": {"listings": []},
            "p2p/contracts": {"contracts": []},
            "comms": {
                "messages": [
                    {
                        "id": "request",
                        "sender_id": "buyer",
                        "topic": "fab",
                        "body": "Need chips",
                        "tick": 4500,
                    }
                ]
            },
            "company/stream?after_seq=0&limit=1000": {
                "company_id": US,
                "latest_seq": 5200,
                "packets": [],
            },
            "leaderboard": {
                "leaderboard": [
                    {
                        "score": {
                            "company_id": US,
                            "credit_debt": 0,
                            "escrowed_cash": 0,
                            "vacuum_shipyard_deployed": False,
                            "assembly_count": 0,
                        }
                    }
                ]
            },
        }

    def get(self, path):
        return self.data[path.removeprefix("/v1/")]
