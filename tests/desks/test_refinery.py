import fcntl
import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

if importlib.util.find_spec("ground.refinery"):
    from ground import refinery as desk
else:
    desk = None


class Refinery(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(desk, "missing BnL refinery controller")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger.sqlite"
        self.health = {
            "world_id": "cislunar_nea",
            "tick": 4500,
            "default_match_ticks": 10080,
            "paused": False,
            "status": "ok",
        }
        self.me = {
            "company_id": "co-36910",
            "home_spaceport_id": "earth_saxavord",
            "tick": 4500,
            "cash_usd": 500,
            "net_economic_value": 520,
        }
        self.hello = {
            "company_id": "co-36910",
            "stream_epoch": 12,
            "current_tick": 4500,
            "latest_seq": 5200,
        }
        self.bid = {
            "side": "buy",
            "id": "B",
            "company_id": "buyer",
            "commodity": "metals",
            "node_id": "leo_return",
            "remaining_qty": 1,
            "limit_price": 125,
            "escrowed_cash": 125,
            "expires_tick": 4600,
        }
        self.ask = dict(
            self.bid,
            side="sell",
            company_id="seller",
            id="A",
            limit_price=100,
            escrowed_cash=0,
        )
        self.book = {
            "tick": 4500,
            "clearing_fee_bps": 0,
            "orders": [self.ask, self.bid],
            "recent_trades": [],
            "min_available_tick": 4468,
        }
        self.data = {
            "health": self.health,
            "company/whoami": self.me,
            "event": {
                "date": "December 12, 2026",
                "default_match_ticks": 10080,
                "tick": 4500,
                "paused": False,
            },
            "catalog": {
                "tick": 4500,
                "meta": {"id": "cislunar_nea"},
                "recipes": [],
                "modules": [],
                "earth_spaceports": [],
                "spot_prices_earth": {},
                "macro_economy": {"sectors": {}},
            },
            "market/orderbook": self.book,
            "comms": {"tick": 4500, "messages": [], "min_available_tick": 4468},
            "p2p/contracts": {"tick": 4500, "contracts": []},
            "p2p/listings": {"tick": 4500, "listings": []},
            "rfps": {"tick": 4500, "rfps": [], "public_utilities": []},
        }

    def scan(self):
        return desk.run(
            self.path, lambda p: self.data[p.removeprefix("/v1/")], lambda: self.hello
        )

    def test_stop_latches(self):
        for row, key, value in [
            (self.me, "company_id", "other"),
            (self.hello, "stream_epoch", 10),
            (self.health, "world_id", "other"),
            (self.health, "tick", 10080),
            (self.data["event"], "date", "other"),
        ]:
            self.path = self.path.with_name(key)
            old = row[key]
            row[key] = value
            self.assertEqual(self.scan()["status"], "stop")
            row[key] = old
            self.assertEqual(self.scan()["status"], "stop")

    def test_stale_and_pause(self):
        self.health["paused"] = True
        self.assertEqual(self.scan()["status"], "paused")
        self.health["paused"] = False
        self.book["tick"] = 4300
        self.assertEqual(self.scan()["status"], "stale")

    def test_replay_and_rollback(self):
        self.assertEqual(self.scan()["profit"], 0)
        self.scan()
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("select count(*) from cycles").fetchone()[0], 1)
            db.execute(
                "insert into transactions values('r1',50000005,5,'metals',0,0,'buyer')"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "insert into transactions values('r1',50000005,5,'metals',0,0,'buyer')"
                )
            db.rollback()
            self.assertEqual(self.scan()["revenue"], 0)
            db.execute(
                "insert into transactions values('r1',50000005,5,'metals',0,0,'buyer')"
            )
            db.commit()
        result = self.scan()
        self.assertEqual((result["status"], result["profit"]), ("stop", 50000000))

    def test_overlap(self):
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.scan()["status"], "busy")

    def test_funded_only_and_no_company_stock(self):
        self.assertEqual(self.scan()["opportunities"][0]["projected_net"], 25)
        for row, key, val in [
            (self.bid, "escrowed_cash", 124),
            (self.ask, "company_id", "co-36910"),
            (self.ask, "node_id", "other"),
            (self.book, "clearing_fee_bps", 1),
            (self.bid, "expires_tick", 4500),
            (self.me, "cash_usd", 99),
        ]:
            old = row[key]
            row[key] = val
            self.assertFalse(self.scan()["opportunities"])
            row[key] = old

    def test_fee_and_all_costs(self):
        costs = {
            "materials": 60,
            "transport": 10,
            "manufacturing": 10,
            "infrastructure": 10,
            "operations": 10,
        }
        self.assertEqual(desk.quote(costs, 0, 1, 100, 130), 125)
        self.assertEqual(desk.quote(costs, 0.01, 1, 100, 130), 127)
        self.assertIsNone(desk.quote(costs, 0.01, 1, 100, 126))
        costs["operations"] = None
        self.assertIsNone(desk.quote(costs, 0, 1, 100, 130))

    def test_freight_and_processing_ceiling(self):
        self.ask.update(
            commodity="rare_earths", remaining_qty=2, node_id="source", limit_price=10
        )
        self.bid.update(commodity="refined_rare", remaining_qty=0.45)
        self.data["p2p/listings"]["listings"] = [
            {
                "company_id": "carrier",
                "node_id": "source",
                "destination_node": "leo_return",
                "service_kind": "haulage",
                "capacity": 2,
                "unit_price": 5,
                "id": "C",
            }
        ]
        self.data["catalog"]["recipes"] = [
            {
                "id": "refine_rare_earths",
                "inputs": {"rare_earths": 1.6},
                "outputs": {"refined_rare": 0.48, "metals": 0.3},
                "required_module": "processor",
                "energy_multiplier": 1.3,
                "heat_multiplier": 1.4,
            }
        ]
        result = self.scan()
        plan = result["batches"][0]
        self.assertEqual((plan["landed"], plan["remaining_cost_ceiling"]), (24, 21))
        self.assertFalse(result["opportunities"])

    def test_cooling_and_slots(self):
        modules = []
        for name, cost, power, heat, cooling in [
            ("frame_orbital", 10, 0, 0, 0),
            ("processor", 10, -60, 50, 0),
            ("solar_array", 5, 100, 0, 0),
            ("radiator", 2, 0, 0, 60),
            ("battery_bank", 1, 0, 0, 0),
        ]:
            modules.append(
                {
                    "kind": name,
                    "slot_capacity": 5,
                    "power_gen_kw": max(power, 0),
                    "power_draw_kw": max(-power, 0),
                    "heat_gen_kw": heat,
                    "heat_reject_kw": cooling,
                    "import_cost": cost,
                    "mass_t": 1,
                }
            )
        recipe = {
            "required_module": "processor",
            "energy_multiplier": 1.3,
            "heat_multiplier": 1.4,
        }
        self.assertEqual(desk.design(modules, recipe, 1)["cost"], 30)
        modules[0]["slot_capacity"] = 4
        self.assertIsNone(desk.design(modules, recipe, 1))

    def test_leads_are_separate_from_receipts(self):
        self.data["comms"]["messages"] = [
            {
                "id": "M",
                "sender_id": "other",
                "recipient_id": "co-36910",
                "topic": "RFQ",
                "body": "need refined_rare",
            }
        ]
        self.data["p2p/contracts"]["contracts"] = [
            {"id": "K", "terms": {"commodity": "metals"}, "status": "proposed"}
        ]
        self.book["recent_trades"] = [{"commodity": "metals", "price": 160}]
        result = self.scan()
        self.assertEqual(result["leads"][0]["id"], "M")
        self.assertEqual(result["contracts"][0]["id"], "K")
        self.assertEqual(result["recent_trades"][0]["price"], 160)
        self.assertEqual(result["active_customers"], [])
        self.assertEqual(result["profit"], 0)

    def test_regression(self):
        self.scan()
        self.hello["latest_seq"] -= 1
        self.assertEqual(self.scan()["status"], "stop")

    def test_return_screen_no_automatic_sale(self):
        cat = self.data["catalog"]
        cat["recipes"] = [
            {
                "id": "refine_rare_earths",
                "inputs": {"rare_earths": 1.6},
                "outputs": {"refined_rare": 0.48, "metals": 0.3},
                "required_module": "processor",
            }
        ]
        cat["spot_prices_earth"] = {"refined_rare": 58500}
        self.book["orders"] = []
        result = self.scan()
        self.assertEqual(
            result.get("export_screens", [{}])[0].get("max_cost_at_mid"), 22464
        )
        self.assertEqual(result["profit"], 0)
        self.assertFalse(result["opportunities"])

    def test_direct_listing_price_respects_competitor_and_fee(self):
        self.bid.update(limit_price=200, escrowed_cash=200)
        self.book["orders"].append(dict(self.ask, id="peer", limit_price=150))
        result = self.scan()
        self.assertEqual(result["opportunities"][0]["listing"], 150)
        self.assertEqual(result.get("purchase_limits", {}).get("B"), 160)
        self.book["orders"].append(dict(self.ask, id="desk", company_id="co-36910"))
        self.assertFalse(self.scan()["opportunities"])

    def test_ledger_reports_owned_stock_and_costs(self):
        self.scan()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "insert into transactions values('batch',0,100,'metals',2,2,null)"
            )
        result = self.scan()
        self.assertEqual(result["inventory"], {"metals": 2})
        self.assertEqual(result["production_t"], {"metals": 2})
        self.assertEqual(result["profit"], -100)
        self.assertEqual(result.get("approved_budget"), 0)

    def test_dashboard_separates_projection_from_profit(self):
        self.scan()
        dashboard = self.path.parent / "dashboard.md"
        self.assertTrue(dashboard.exists())
        text = dashboard.read_text()
        self.assertIn("$0.00 / $50,000,000", text)
        self.assertIn("metals", text)
        self.assertIn("$25.00", text)
        self.health["paused"] = True
        self.scan()
        self.assertNotIn("$25.00", dashboard.read_text())

    def test_authorized_restart_preserves_history_and_stops_again(self):
        self.hello["stream_epoch"] = 11
        self.scan()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("delete from cycles")
            db.execute(
                """insert into cycles(tick,seq,report) values(4461,5123,'{"company":"co-36910","world":"cislunar_nea","epoch":9}')"""
            )
            db.execute(
                "insert or ignore into stopped values('stream identity, horizon or continuity changed')"
            )
            db.execute("insert into transactions values('prior',0,7,'metals',1,0,null)")
        result = self.scan()
        self.assertEqual(result["status"], "read-only")
        self.assertEqual(result["epoch"], 11)
        self.assertEqual(result["profit"], -7)
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("select count(*) from cycles").fetchone()[0], 2)
        self.hello["stream_epoch"] = 12
        self.assertEqual(self.scan()["status"], "stop")
        self.hello["stream_epoch"] = 11
        self.assertEqual(self.scan()["status"], "stop")

    def test_orbital_site_limits(self):
        self.bid["commodity"] = "lox"
        cat = self.data["catalog"]
        cat["nodes"] = [
            {
                "id": "leo_return",
                "kind": "orbital",
                "has_atmosphere": False,
                "collision_risk_pct": 100,
            }
        ]
        recipe = {
            "id": "electrolyze_ice",
            "inputs": {"water_ice": 1.8},
            "outputs": {"lox": 1.6},
            "required_module": "processor",
        }
        cat["recipes"] = [
            recipe,
            dict(recipe, id="sabatier_methalox", requires_co2_atmosphere=True),
        ]
        plans = self.scan()["batches"]
        self.assertEqual([p["recipe"] for p in plans], ["electrolyze_ice"])
        self.assertEqual(plans[0]["collision_risk_pct"], 100)

    def test_remote_margin_requires_verified_freight(self):
        self.book["clearing_fee_bps"] = 50
        self.bid.update(limit_price=4500, remaining_qty=4, escrowed_cash=18000)
        self.ask.update(node_id="leo_freeflyer", limit_price=3500, remaining_qty=15)
        result = self.scan()
        self.assertEqual(
            result.get("delivery_inquiries", [{}])[0].get("max_extra_total"), 240
        )
        self.assertFalse(result["opportunities"])
        self.ask["limit_price"] = 3560
        self.assertFalse(self.scan()["delivery_inquiries"])
        self.ask.update(limit_price=3500, company_id="co-36910")
        self.assertFalse(self.scan()["delivery_inquiries"])

    def test_prior_supplier_is_only_a_lead(self):
        self.book["orders"] = [self.bid]
        self.book["recent_trades"] = [
            {
                "id": "T",
                "commodity": "metals",
                "node_id": "leo_return",
                "seller_id": "source",
                "buyer_id": "other",
                "quantity": 1,
                "price": 100,
                "tick": 4498,
            }
        ]
        self.scan()
        self.book["recent_trades"] = []
        for data in self.data.values():
            data["tick"] = 4501
        self.hello["current_tick"] = 4501
        result = self.scan()
        self.assertEqual(
            result.get("seller_history", [{}])[0].get("seller_id"), "source"
        )
        self.assertFalse(result["opportunities"])
        self.assertEqual(result["profit"], 0)
        self.bid["company_id"] = "source"
        self.assertFalse(self.scan()["seller_history"])

    def test_resume_epoch_twelve_preserves_stop_on_next_reset(self):
        self.scan()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """insert into cycles(tick,seq,report) values(5331,6352,'{"company":"co-36910","world":"cislunar_nea","epoch":11}')"""
            )
            db.execute(
                "insert into stopped values('stream identity, horizon or continuity changed')"
            )
        for d in self.data.values():
            d["tick"] = 5442
        self.hello.update(stream_epoch=12, current_tick=5442, latest_seq=6597)
        r = self.scan()
        self.assertEqual(r["status"], "read-only")
        self.assertEqual(r["resumed_from_epoch"], 11)
        self.assertEqual(self.scan()["epoch"], 12)
        self.hello["stream_epoch"] = 13
        self.assertEqual(self.scan()["status"], "stop")
        self.hello["stream_epoch"] = 12
        self.assertEqual(self.scan()["status"], "stop")

    def test_oxygen_cost_limit_no_stock_or_delivery(self):
        self.bid.update(
            commodity="lox",
            remaining_qty=41.299,
            limit_price=2600,
            escrowed_cash=107377.4,
        )
        self.book["clearing_fee_bps"] = 50
        self.data["catalog"].update(
            spot_prices_earth={"lox": 140.4},
            earth_spaceports=[
                {
                    "id": "earth_saxavord",
                    "manufacturing_cost_mult": 0.93,
                    "propellant_cost_mult": 0.86,
                }
            ],
            economy={
                "market": {"bid_ask_spread": 0.14},
                "company": {"commercial_rideshare_per_t": 9500},
            },
        )
        r = self.scan()
        fuel = r.get("fuel", [{}])[0]
        self.assertEqual(fuel.get("max_cost_per_t"), 2067)
        self.assertEqual(fuel["max_total_before_sale_fee"], 85365.03)
        self.assertLess(fuel["max_delivery_and_operations_per_t"], 1938)
        self.assertGreater(fuel["max_delivery_and_operations_per_t"], 1935)
        self.assertFalse(fuel["stock_backed"])
        self.assertFalse(r["opportunities"])

    def test_fuel_inquiries_and_depots_do_not_imply_custody(self):
        self.book["orders"] = []
        words = [
            "LOX",
            "LH2",
            "LCH4",
            "RP-1",
            "RP1",
            "xenon",
            "liquid oxygen",
            "hydrogen",
            "methane",
            "fuel",
            "propellant",
            "kerosene",
        ]
        self.data["comms"]["messages"] = [
            {"id": w, "topic": "Buy", "body": w, "sender_id": "customer"} for w in words
        ]
        self.data["comms"]["messages"].append(
            {"id": "own", "sender_id": "co-36910", "body": "LOX"}
        )
        depot = {
            "service_kind": "depot_fuel",
            "company_id": "supplier",
            "id": "D",
            "node_id": "leo_return",
            "capacity": 15,
            "unit_price": 1000,
        }
        self.data["p2p/listings"]["listings"] = [
            depot,
            dict(depot, company_id="co-36910", id="own"),
        ]
        r = self.scan()
        self.assertEqual([m["id"] for m in r["leads"]], words)
        self.assertEqual([s["id"] for s in r["services"]], ["D"])
        self.assertFalse(r["inventory"])
        self.assertFalse(r["opportunities"])

    def test_fuel_ask_minimum_resale_includes_both_fees(self):
        self.book["orders"] = [self.ask]
        self.ask.update(commodity="lox", limit_price=2000, remaining_qty=6.9)
        self.book["clearing_fee_bps"] = 50
        r = self.scan()
        self.assertEqual(
            r.get("fuel_supply", [{}])[0].get("minimum_local_resale"), 2529
        )
        self.assertFalse(r["opportunities"])
        self.assertEqual(r["profit"], 0)

    def test_repeat_demand_deduplicated_and_priced_against_competition(self):
        self.ask.update(commodity="lox", limit_price=2600)
        self.book.update(orders=[self.ask], clearing_fee_bps=50)
        trade = {
            "buyer_id": "co-38318",
            "seller_id": "co-37699",
            "node_id": "leo_return",
            "commodity": "lox",
            "quantity": 9.544,
            "price": 2600,
            "tick": 4498,
            "id": "T",
        }
        self.book["recent_trades"] = [
            trade,
            dict(trade, id="own", buyer_id="co-36910"),
            dict(trade, id="internal", seller_id="co-36910"),
        ]
        self.scan()
        for d in self.data.values():
            d["tick"] = 4501
        self.hello["current_tick"] = 4501
        result = self.scan()
        plans = result.get("buyer_quotes", [])
        self.assertEqual(len(plans), 1)
        plan = plans[0]
        self.assertEqual(plan["observed_t"], 9.544)
        self.assertEqual(plan["buyer"], "co-38318")
        self.assertEqual(plan["indicative_price"], 2599)
        self.assertEqual(plan["max_delivered_ask"], 2055.92)
        self.assertIn("leo_return", plan["buyer_draft"])
        self.assertFalse(result["opportunities"])
        self.assertEqual(result["profit"], 0)
        self.book["orders"].append(dict(self.ask, company_id="co-36910", id="reserved"))
        self.assertFalse(self.scan()["buyer_quotes"])

    def test_trading_authorization_reserves_cash_and_excludes_other_desks(self):
        self.assertTrue(hasattr(desk, "order_plan"), "missing trading gate")
        self.ask.update(commodity="lox", limit_price=1600, remaining_qty=100)
        self.bid.update(
            commodity="lox", limit_price=2600, remaining_qty=100, escrowed_cash=260000
        )
        self.book["clearing_fee_bps"] = 50
        self.me["cash_usd"] = 2000000
        state = self.scan()
        plan = desk.order_plan(state, self.book, {}, set())
        self.assertEqual(plan["action"]["quantity"], 38.461)
        self.assertEqual(plan["action"]["limit_price"], 1600)
        self.assertEqual(plan["action"]["ttl_ticks"], 1)
        self.assertIsNone(desk.order_plan(state, self.book, {}, {"B"}))
        self.assertIsNone(
            desk.order_plan(dict(state, expenditure=100000), self.book, {}, set())
        )
        self.assertIsNone(
            desk.order_plan(dict(state, cash=850000), self.book, {}, set())
        )
        self.bid["escrowed_cash"] = 0
        self.assertIsNone(desk.order_plan(state, self.book, {}, set()))
        self.bid["escrowed_cash"] = 260000
        self.ask["limit_price"] = 2100
        self.assertIsNone(desk.order_plan(state, self.book, {}, set()))

    def test_only_settled_fills_recorded_once_and_stock_segregated(self):
        self.assertTrue(hasattr(desk, "record_fills"), "missing fill settlement")
        self.scan()
        trade = {
            "id": "trd-1",
            "quantity": 2,
            "price": 100,
            "buyer_id": "co-36910",
            "seller_id": "supplier",
            "node_id": "leo_return",
            "commodity": "lox",
        }
        plan = {
            "action": {
                "side": "buy",
                "quantity": 2,
                "limit_price": 100,
                "node_id": "leo_return",
                "commodity": "lox",
            },
            "fee": 0.005,
        }
        with closing(sqlite3.connect(self.path)) as db, db:
            for _ in range(2):
                desk.record_fills(db, plan, [trade])
            self.assertEqual(desk.ledger(db)["profit"], -201)
            lots = desk.stock(db)
            self.assertEqual(lots[("leo_return", "lox")], (2, 201))
            with self.assertRaises(ValueError):
                desk.record_fills(db, plan, [dict(trade, id="bad", buyer_id="other")])
            plan["action"].update(side="sell", limit_price=150)
            sale = dict(
                trade,
                id="trd-2",
                quantity=1,
                price=150,
                buyer_id="buyer",
                seller_id="co-36910",
            )
            desk.record_fills(db, plan, [sale])
            self.assertEqual(desk.stock(db)[("leo_return", "lox")], (1, 100.5))
            self.assertEqual(desk.ledger(db)["profit"], -51.75)
            with self.assertRaises(ValueError):
                desk.record_fills(db, plan, [dict(sale, id="excess", quantity=2)])

    def test_live_sell_never_touches_other_nodes_or_below_margin(self):
        self.assertTrue(hasattr(desk, "order_plan"), "missing exit gate")
        self.bid.update(commodity="lox", limit_price=126, escrowed_cash=126)
        self.book["orders"] = [self.bid]
        self.book["clearing_fee_bps"] = 50
        state = self.scan()
        self.assertIsNone(
            desk.order_plan(state, self.book, {("other", "lox"): (1, 100)}, set())
        )
        self.assertIsNone(
            desk.order_plan(state, self.book, {("leo_return", "lox"): (1, 101)}, set())
        )
        plan = desk.order_plan(
            state, self.book, {("leo_return", "lox"): (1, 100)}, set()
        )
        self.assertEqual(plan["action"]["side"], "sell")
        self.assertEqual(plan["action"]["quantity"], 1)

    def test_interrupted_order_stays_pending_and_refuses_unrelated_receipts(self):
        self.assertTrue(hasattr(desk, "send_once"), "missing durable order intent")
        self.scan()
        plan = {
            "key": "K",
            "action": {
                "side": "buy",
                "quantity": 1,
                "node_id": "leo_return",
                "commodity": "lox",
                "limit_price": 100,
            },
            "fee": 0.005,
        }

        def timeout(*args):
            raise TimeoutError()

        with (
            closing(sqlite3.connect(self.path)) as db,
            db,
            self.assertRaises(TimeoutError),
        ):
            desk.send_once(db, plan, 5200, timeout)
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(desk.send_once(db, plan, 5200, timeout), "pending")
            self.assertEqual(
                desk.recover_order(
                    db,
                    {
                        "company_id": "co-36910",
                        "min_available_seq": 5201,
                        "current_tick": 4509,
                        "packets": [
                            {
                                "kind": "action_receipt",
                                "tick": 4501,
                                "data": {"ok": True, "created_id": "msg-1"},
                            }
                        ],
                    },
                ),
                "pending",
            )
            self.assertEqual(desk.ledger(db)["expenditure"], 0)
            page = {
                "company_id": "co-36910",
                "min_available_seq": 5201,
                "current_tick": 4509,
                "packets": [
                    {
                        "kind": "action_receipt",
                        "tick": 4501,
                        "data": {"ok": True, "created_id": "ord-1"},
                    },
                    {
                        "kind": "order_fill",
                        "tick": 4501,
                        "data": {
                            "id": "trd-1",
                            "buyer_id": "co-36910",
                            "seller_id": "source",
                            "quantity": 1,
                            "price": 99,
                            "node_id": "leo_return",
                            "commodity": "lox",
                        },
                    },
                ],
            }
            self.assertEqual(desk.recover_order(db, page), "settled")
            self.assertAlmostEqual(desk.ledger(db)["expenditure"], 99.495)
            self.assertEqual(desk.send_once(db, plan, 5200, timeout), "duplicate")

    def test_live_cycle_private_inbox_and_no_unfunded_order(self):
        self.assertTrue(hasattr(desk, "operate"), "missing live cycle")
        self.data["company/stream?after_seq=0&limit=1000"] = {
            "company_id": "co-36910",
            "current_tick": 4500,
            "packets": [
                {
                    "kind": "dm_received",
                    "data": {
                        "id": "M",
                        "sender_id": "co-38318",
                        "recipient_id": "co-36910",
                        "body": "Please quote LOX",
                        "topic": "fuel",
                    },
                }
            ],
        }
        self.book["orders"] = [self.ask]
        state = desk.run(
            self.path,
            lambda p: self.data[p.removeprefix("/v1/")],
            lambda: self.hello,
            post=lambda *a: self.fail("unfunded order"),
        )
        self.assertEqual(state["approved_budget"], 100000)
        self.assertEqual(state["inbox"][0]["id"], "M")
        self.assertEqual(state["execution"], "hold")
        self.assertEqual(state["profit"], 0)

    def test_one_cycle_exits_confirmed_purchase_and_honors_reservations(self):
        self.assertTrue(hasattr(desk, "assignments"), "missing fresh assignment check")
        from unittest.mock import patch

        self.me["cash_usd"] = 1500000
        self.book["clearing_fee_bps"] = 50
        self.ask.update(commodity="lox", limit_price=1600, remaining_qty=6.4)
        self.bid.update(
            commodity="lox", limit_price=2050, remaining_qty=6.4, escrowed_cash=13120
        )
        stream = {
            "company_id": "co-36910",
            "current_tick": 4500,
            "min_available_seq": 5190,
            "packets": [],
        }

        def get(path):
            if path.startswith("/v1/company/stream?"):
                return stream
            return self.data[path.removeprefix("/v1/")]

        def post(path, body):
            a = body["actions"][0]
            buy = a["side"] == "buy"
            self.book["orders"].remove(self.ask if buy else self.bid)
            tick = self.book["tick"] + 1
            seq = self.hello["latest_seq"]
            t = {
                "id": "trd-" + a["side"],
                "node_id": a["node_id"],
                "commodity": a["commodity"],
                "price": a["limit_price"],
                "quantity": a["quantity"],
                "buyer_id": "co-36910" if buy else "buyer",
                "seller_id": "seller" if buy else "co-36910",
            }
            stream.update(
                current_tick=tick + 2,
                packets=[
                    {
                        "kind": "action_receipt",
                        "tick": tick,
                        "seq": seq + 1,
                        "data": {"created_id": "ord-" + a["side"], "ok": True},
                    },
                    {"kind": "order_fill", "tick": tick, "seq": seq + 2, "data": t},
                ],
            )
            for d in self.data.values():
                d["tick"] = tick + 2
            self.hello.update(current_tick=tick + 2, latest_seq=seq + 2)
            return {"company_id": "co-36910", "queued": 1}

        with patch.object(desk, "assignments", return_value={"B"}):
            held = desk.run(self.path, get, lambda: self.hello, post=post)
            self.assertEqual(held["expenditure"], 0)
        with patch.object(desk, "assignments", return_value=set()):
            result = desk.run(self.path, get, lambda: self.hello, post=post)
        self.assertEqual(result["revenue"], 13120)
        self.assertAlmostEqual(result["expenditure"], 10356.8)
        self.assertAlmostEqual(result["profit"], 2763.2)
        self.assertFalse(result["inventory"])

    def test_assignment_snapshot_must_belong_to_this_company(self):
        self.assertTrue(hasattr(desk, "assignments"), "missing assignment validation")
        board = {"company": "other", "tick": 4500, "opportunities": {}}
        self.assertIsNone(desk.assignments(4500, board))
        board.update(
            company="co-36910",
            opportunities={"B": {"owner": "Ground"}, "C": {"owner": "Refinery"}},
        )
        self.assertEqual(desk.assignments(4500, board), {"B"})
        self.assertIsNone(desk.assignments(4900, board))

    def test_stream_restart_requires_same_match_orders_and_no_pending_trade(self):
        for scenario in ("same", "unrelated", "pending"):
            with self.subTest(scenario=scenario):
                self.path = self.path.with_name(scenario + ".sqlite")
                self.ask.update(id="ord-100", created_tick=4400)
                self.book["orders"] = [
                    self.ask,
                    dict(self.ask, id="ord-101", company_id="seller2"),
                    self.bid,
                ]
                self.hello.update(stream_epoch=12, current_tick=4500, latest_seq=5200)
                for d in self.data.values():
                    d["tick"] = 4500
                self.scan()
                if scenario == "unrelated":
                    self.book["orders"][1]["created_tick"] = 4499
                if scenario == "pending":
                    with closing(sqlite3.connect(self.path)) as db, db:
                        db.execute(
                            "insert into orders values('lost',5200,'{}','pending')"
                        )
                self.hello.update(stream_epoch=13, current_tick=4502, latest_seq=5202)
                for d in self.data.values():
                    d["tick"] = 4502
                r = self.scan()
                if scenario == "same":
                    self.assertEqual(r["status"], "read-only")
                    self.assertEqual(r["epoch"], 13)
                    self.assertEqual(r["resumed_from_epoch"], 12)
                    self.assertEqual(self.scan()["epoch"], 13)
                else:
                    self.assertEqual(r["status"], "stop")
