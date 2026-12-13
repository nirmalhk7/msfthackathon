import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

if importlib.util.find_spec("ground.pharma"):
    from ground import pharma
else:
    pharma = None


class Pharma(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(pharma, "missing read-only Pharma controller")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger.sqlite"
        self.h = {
            "world_id": "cislunar_nea",
            "tick": 4500,
            "default_match_ticks": 10080,
            "paused": False,
        }
        self.me = {
            "company_id": "co-36910",
            "home_spaceport_id": "earth_saxavord",
            "tick": 4500,
        }
        self.stream = {
            "company_id": "co-36910",
            "stream_epoch": 10,
            "current_tick": 4500,
            "latest_seq": 5200,
        }
        self.pages = {
            "/v1/health": self.h,
            "/v1/company/whoami": self.me,
            "/v1/event": dict(self.h, date="December 12, 2026"),
        }
        self.item = "zero_g_biopharma"

    def cycle(self):
        return pharma.run(self.path, self.pages.__getitem__, lambda: self.stream)

    def test_wrong_company_latches_before_market_reads(self):
        self.me["company_id"] = "other"
        self.assertEqual(self.cycle()["status"], "stop")
        self.pages.clear()
        self.assertEqual(self.cycle()["status"], "stop")

    def test_epoch_change(self):
        self.stream["stream_epoch"] = 11
        self.assertEqual(self.cycle()["status"], "stop")

    def test_end(self):
        self.h["tick"] = 10080
        self.assertEqual(self.cycle()["status"], "stop")

    def test_world(self):
        self.h["world_id"] = "other"
        self.assertEqual(self.cycle()["status"], "stop")

    def test_pause_and_overlap(self):
        self.h["paused"] = True
        self.assertEqual(self.cycle()["status"], "paused")
        with pharma.lock(self.path):
            self.assertEqual(self.cycle()["status"], "busy")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_verified_receipts_once_no_internal_credit(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            pharma.accounts(db)
            for who in ["external", "external", "co-36910"]:
                pharma.settle(db, who, who, 50_000_100_00, 10000, 500)
            result = pharma.accounts(db)
            self.assertEqual(result["net_profit"], 50_000_000)
            self.assertEqual(result["negotiated_savings"], 5)
            self.assertEqual(result["operating_expenditure"], 100)
        self.pages.clear()
        self.assertEqual(self.cycle()["status"], "stop")

    def test_margins_and_incomplete_costs(self):
        costs = {
            "inputs": 50,
            "freight": 10,
            "manufacturing": 20,
            "infrastructure": 10,
            "downtime": 5,
            "losses": 5,
            "fees": 0,
        }
        result = pharma.negotiate(costs, 2, 125, 0, 0, 0)
        self.assertEqual(result["floor_per_t"], 62.5)
        self.assertEqual(result["target_per_t"], 70)
        self.assertEqual(result["max_inputs"], 50)
        self.assertEqual(result["profit"], 25)
        self.assertEqual(result["decision"], "counter")
        self.assertEqual(
            pharma.negotiate(costs, 2, 125, 0.005, 0, 0)["decision"], "walk"
        )
        del costs["losses"]
        self.assertEqual(pharma.negotiate(costs, 2, 200, 0, 0, 0)["decision"], "hold")

    def test_no_credit_for_own_orders_or_unavailable_return(self):
        rows = [
            {
                "id": str(i),
                "company_id": who,
                "node_id": "leo_return",
                "commodity": "silicon",
                "side": "sell",
                "expires_tick": 4600,
                "remaining_qty": 1,
                "limit_price": price,
            }
            for i, (who, price) in enumerate(
                [("co-36910", 1), ("a", 100), ("a", 110), ("b", 120)]
            )
        ]
        book = {"tick": 4500, "clearing_fee_bps": 50, "orders": rows}
        desk = pharma.Procurement(book, [])
        sources = pharma.procure(desk, {"silicon": 0.2}, "leo_return")
        self.assertEqual([s["supplier"] for s in sources["silicon"]], ["a", "b"])
        self.assertAlmostEqual(sources["silicon"][0]["landed"], 20.1)
        self.assertEqual(pharma.freight(desk, "leo_return", 0.45, {"earth"}), [])

    def test_earth_impact_and_evasion(self):
        sector = {"tick_world_supply": 0, "demand_capacity": 130}
        self.assertAlmostEqual(pharma.export(241800, 0.45, sector), 108687.77, delta=1)
        state = {
            "solar_gen_kw": 100,
            "nuclear_gen_kw": 0,
            "base_draw_kw": 20,
            "full_duty_draw_kw": 40,
            "bus_temp_k": 300,
            "sel_latched": False,
            "collision_risk_pct": 1,
        }
        self.assertEqual(pharma.survival(state)["duty_cycle"], 0)
        state["collision_risk_pct"] = 0
        self.assertEqual(pharma.survival(state)["duty_cycle"], 1)

    def test_private_inbox_dedup_and_history(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            messages = [
                {
                    "id": "m",
                    "sender_id": "x",
                    "topic": "buy",
                    "body": "buy biopharma",
                    "tick": 4500,
                }
            ]
            for _ in range(2):
                pharma.review(db, messages, [], [])
            self.assertEqual(len(pharma.review(db, [], [], [])), 1)

    def test_market_cycle_keeps_unfunded_batch_out_of_profit(self):
        self.assertTrue(hasattr(pharma, "analyze"), "missing market analysis")
        sector = {"demand_capacity": 130, "tick_world_supply": 0, "saturation_ratio": 0}
        recipe = {
            "id": self.item,
            "inputs": {"silicon": 0.2},
            "outputs": {self.item: 0.45},
            "required_module": "shipyard_core",
        }
        cat = {
            "meta": {"id": "cislunar_nea"},
            "recipes": [recipe],
            "modules": [],
            "nodes": [{"kind": "orbital", "id": "leo_return"}],
            "earth_spaceports": [
                {"id": "earth_saxavord", "manufacturing_cost_mult": 1}
            ],
            "spot_prices_earth": {self.item: 241800},
        }
        pages = {
            "catalog": cat,
            "market/orderbook": {
                "orders": [],
                "recent_trades": [],
                "clearing_fee_bps": 50,
                "macro_economy": {"sectors": {"zero_g_manufacturing": sector}},
            },
            "comms": {"messages": []},
            "p2p/contracts": {"contracts": []},
            "p2p/listings": {"listings": []},
            "rfps": {"rfps": []},
            "leaderboard": {"leaderboard": []},
        }
        for name, page in pages.items():
            self.pages["/v1/" + name] = dict(page, tick=4500)
        self.pages["/v1/company/stream?after_seq=0&limit=1000"] = dict(
            self.stream, packets=[], has_more=False
        )
        for _ in range(2):
            report = self.cycle()
            self.assertEqual(report["net_profit"], 0)
            self.assertEqual(report["routes"]["leo_return"]["missing"], ["silicon"])
            self.assertEqual(
                report["routes"]["leo_return"]["terms"]["decision"], "hold"
            )
            self.assertAlmostEqual(report["gross_reference"], 108810)
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("select count(*) from cycles").fetchone()[0], 1)

    def test_early_end(self):
        self.h["status"] = "finished"
        self.h["paused"] = True
        self.assertEqual(self.cycle()["status"], "stop")

    def test_cost_evidence_expires_and_supports_counteroffer(self):
        self.assertTrue(hasattr(pharma, "screen"))
        with closing(sqlite3.connect(self.path)) as db:
            pharma.accounts(db)
            db.execute(
                "insert into estimates values(?,?,?,?,?,?,?,?,?,?,?)",
                ("leo_return", "proof", 4510, 20, 10, 5, 5, 0, 0, 0, 1),
            )
            self.assertEqual(
                pharma.screen(db, "leo_return", 4500, 50, 10, 2, 150)["profit"], 50
            )
            self.assertEqual(
                pharma.screen(db, "leo_return", 4510, 50, 10, 2, 150)["decision"],
                "hold",
            )
            self.assertEqual(
                pharma.screen(db, "leo_return", 4500, 50, None, 2, 150)["decision"],
                "hold",
            )

    def test_only_assigned_inventory_and_obligations(self):
        with closing(sqlite3.connect(self.path)) as db:
            self.assertIn("inventory", pharma.accounts(db))
            db.execute("insert into lots values('lot1','silicon',0.2,2000)")
            db.execute("insert into commitments values('contract1',4501,15000)")
            result = pharma.accounts(db)
            self.assertEqual(result["inventory_value"], 20)
            self.assertEqual(result["inventory"], {"silicon": 0.2})
            self.assertEqual(result["outstanding_liabilities"], 150)
            self.assertEqual(result["net_profit"], 0)

    def test_anchors_need_comparables_and_profitable_terms(self):
        self.assertTrue(hasattr(pharma, "anchors"))
        terms = {"decision": "counter", "target_per_t": 100, "max_inputs": 60}
        self.assertEqual(pharma.anchors(terms, [], False), {})
        self.assertEqual(
            pharma.anchors(terms, [100, 90, 80], True),
            {"opening_buy": 60, "opening_sale_per_t": 130},
        )
        self.assertEqual(pharma.anchors({"decision": "walk"}, [100, 90, 80], True), {})

    def test_quote_competes_then_steps_down_to_margin_floor(self):
        self.assertTrue(hasattr(pharma, "price_quote"), "missing volume quote")
        self.assertEqual(pharma.price_quote(200, 100, 0, 0, []), 140)
        self.assertEqual(pharma.price_quote(200, 100, 0, 0, [135]), 134)
        self.assertEqual(pharma.price_quote(200, 100, 0, 1, [], 140), 133)
        self.assertEqual(pharma.price_quote(200, 100, 0, 2, [], 130), 125)
        self.assertIsNone(pharma.price_quote(200, 100, 0, 2, [], 125))
        self.assertEqual(pharma.price_quote(200, 100, 0.005, 2, [], 130), 126)

    def test_no_discount_on_buyer_signal_or_duplicate_window(self):
        self.assertTrue(hasattr(pharma, "quote_stage"), "missing quote trigger")
        report = {
            "tick": 5550,
            "company": "co-36910",
            "status": "read-only",
            "confirmed_contracts": [],
            "gross_revenue": 0,
            "active_negotiations": [],
            "trades": [],
            "bids": [],
            "direct": [],
            "tenders": [],
            "history": [],
            "company_contracts": [],
        }
        self.assertEqual(pharma.quote_stage(report, []), 0)
        prior = [(5550, 140, "msg-1")]
        report["tick"] = 5580
        self.assertIsNone(pharma.quote_stage(report, prior))
        report["tick"] = 5600
        self.assertEqual(pharma.quote_stage(report, prior), 1)
        self.assertIsNone(pharma.quote_stage(report, [(5550, 140, None)]))
        for key, row in [
            ("bids", {"commodity": self.item}),
            ("trades", {"commodity": self.item}),
            ("active_negotiations", {"id": "p"}),
            ("confirmed_contracts", {"id": "c"}),
            ("direct", {"data": {"body": "Interested in biopharma"}}),
        ]:
            self.assertIsNone(pharma.quote_stage(report | {key: [row]}, prior))
        self.assertIsNone(pharma.quote_stage(report | {"status": "stop"}, []))

    def test_resume_only_known_checkpoint(self):
        self.h["paused"] = True
        self.h["tick"] = self.stream["current_tick"] = 5570
        self.stream.update(stream_epoch=12, latest_seq=6750)
        self.assertEqual(self.cycle()["status"], "stop")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("insert into cycles values(4725,5518,'{}')")
        self.assertEqual(self.cycle()["status"], "paused")
        self.stream["stream_epoch"] = 13
        self.assertEqual(self.cycle()["status"], "stop")
        self.stream["stream_epoch"] = 12
        self.assertEqual(self.cycle()["status"], "stop")

    def test_indication_transparent_and_recorded_once(self):
        self.assertTrue(hasattr(pharma, "indicate"), "missing nonbinding quotes")
        report = {
            "tick": 5570,
            "company": "co-36910",
            "status": "read-only",
            "confirmed_contracts": [],
            "gross_revenue": 0,
            "active_negotiations": [],
            "trades": [],
            "bids": [],
            "direct": [],
            "tenders": [],
            "history": [],
            "company_contracts": [],
            "asks": [],
            "inventory": {},
            "current_earth_price_per_t": 240000,
            "recipe": {"outputs": {self.item: 0.45}},
        }
        with closing(sqlite3.connect(self.path)) as db:
            first = pharma.indicate(db, report)
            self.assertIn("no stock", first["body"].lower())
            self.assertIn("nonbinding", first["body"].lower())
            self.assertEqual(first["price"], 216000)
            self.assertIsNone(pharma.indicate(db, report))
            self.assertIsNone(pharma.indicate(db, report | {"tick": 5630}))
            pharma.confirm(
                db,
                [
                    {
                        "sender_id": "co-36910",
                        "body": first["body"],
                        "id": "msg-123",
                        "tick": 5571,
                    }
                ],
            )
            second = pharma.indicate(db, report | {"tick": 5630})
            self.assertEqual(second["price"], 205200)
            self.assertIn("0.90", second["body"])

    def test_public_quote_requires_verified_match_and_confirms_from_comms(self):
        self.assertTrue(hasattr(pharma, "publish"), "missing quote delivery")
        report = {
            "tick": 5570,
            "company": "co-36910",
            "status": "read-only",
            "confirmed_contracts": [],
            "gross_revenue": 0,
            "active_negotiations": [],
            "trades": [],
            "bids": [],
            "direct": [],
            "tenders": [],
            "history": [],
            "company_contracts": [],
            "asks": [],
            "inventory": {},
            "current_earth_price_per_t": 240000,
            "recipe": {"outputs": {self.item: 0.45}},
        }
        messages = []

        def post(path, body):
            self.assertEqual(path, "/v1/company/actions")
            (action,) = body["actions"]
            self.assertIsNone(action["recipient_id"])
            self.assertEqual(action["kind"], "send_comms")
            messages.append(
                {
                    "sender_id": "co-36910",
                    "body": action["body"],
                    "id": "msg-123",
                    "tick": 5571,
                }
            )
            return {"company_id": "co-36910", "queued": 1}

        def get(path):
            return {"/v1/comms": {"messages": messages, "tick": 5571}}[path]

        with closing(sqlite3.connect(self.path)) as db:
            self.assertIsNone(pharma.publish(db, report, get, post))
            report["epoch"] = 12
            self.assertEqual(
                pharma.publish(db, report, get, post)["message"], "msg-123"
            )
            self.assertIsNone(pharma.publish(db, report, get, post))
            self.assertEqual(len(messages), 1)
