import fcntl
import importlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

US = "co-36910"
PORT = "earth_saxavord"


class Freight(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(
            importlib.util.find_spec("ground.freight"), "missing freight controller"
        )
        self.f = importlib.import_module("ground.freight")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.health = {
            "world_id": "cislunar_nea",
            "tick": 5000,
            "default_match_ticks": 10080,
            "paused": False,
            "status": "ok",
        }
        self.header = {
            "company_id": US,
            "current_tick": 5000,
            "stream_epoch": 10,
            "latest_seq": 5500,
        }
        self.offer = {
            "id": "l",
            "company_id": "seller",
            "node_id": PORT,
            "destination_node": "leo_return",
            "capacity": 12,
            "unit_price": 10000,
            "description": "10t minimum, $10k/t",
            "service_kind": "launch_rideshare",
        }
        self.contract = {
            "id": "c",
            "proposer_id": "buyer",
            "counterparty_id": US,
            "status": "proposed",
            "payment": 180000,
            "deadline_tick": 5100,
            "terms": {
                "kind": "haulage",
                "from_node": PORT,
                "to_node": "leo_return",
                "commodity": "metals",
                "quantity": 10,
            },
        }
        self.data = {
            "/v1/health": self.health,
            "/v1/event": dict(self.health, date="December 12, 2026"),
            "/v1/company/whoami": {
                "company_id": US,
                "home_spaceport_id": PORT,
                "tick": 5000,
                "cash_usd": 123,
                "net_economic_value": 345,
            },
            "/v1/company/stream?after_seq=0&limit=1000": {
                "company_id": US,
                "current_tick": 5000,
                "latest_seq": 5500,
                "has_more": False,
                "packets": [
                    {
                        "kind": "telemetry_pulse",
                        "tick": 5000,
                        "data": {
                            "assemblies": [],
                            "home_weather": {"clearance": "clear"},
                        },
                    },
                    {
                        "kind": "dm_received",
                        "tick": 5000,
                        "seq": 5500,
                        "data": {"sender_id": "buyer", "body": "Need freight"},
                    },
                ],
            },
            "/v1/comms": {"messages": []},
            "/v1/catalog": {
                "tick": 5000,
                "meta": {"id": "cislunar_nea"},
                "economy": {"market": {"bid_ask_spread": 0.14}},
                "nodes": [
                    {
                        "id": "leo_return",
                        "kind": "orbital",
                        "collision_risk_pct": 100,
                        "orbital_debris_t": 5,
                    }
                ],
                "earth_spaceports": [{"id": PORT, "manufacturing_cost_mult": 0.93}],
                "spot_prices_by_hub": {PORT: {"lox": 100, "lch4": 200, "lh2": 500}},
            },
            "/v1/p2p/contracts": {"contracts": [self.contract]},
            "/v1/p2p/listings": {
                "listings": [
                    self.offer,
                    dict(self.offer, id="pad", destination_node=None),
                ]
            },
            "/v1/rfps": {"rfps": []},
            "/v1/market/orderbook": {"orders": []},
            "/v1/leaderboard": {"leaderboard": []},
        }

    def cycle(self):
        return self.f.run(self.root, self.data.__getitem__, lambda: self.header)

    def test_no_sale_from_ad_or_escrow(self):
        r = self.cycle()
        self.assertEqual(r["metrics"]["available_t"], 0)
        self.assertEqual(r["metrics"]["profit"], 0)
        self.assertEqual(r["routes"][0]["quotes"][0]["freight"], 100000)
        self.assertEqual(len(r["routes"][0]["quotes"]), 1)
        self.assertEqual(r["routes"][0]["risk_pct"], 100)
        self.assertFalse(r["routes"][0]["bookable"])
        self.assertEqual(r["alerts"], ["c"])
        self.assertFalse(self.cycle()["alerts"])
        self.assertEqual((self.root / "ledger.sqlite").stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.root / "dashboard.json").is_file())

    def test_local_goods_match_independent_carriers_without_counting_as_lift(self):
        rows = self.data["/v1/p2p/listings"]["listings"]
        goods = dict(
            self.offer,
            id="kit",
            company_id="vendor",
            service_kind="commodity_supply",
            unit_price=95000,
        )
        rows.extend(
            [
                goods,
                dict(goods, id="own", company_id=US),
                dict(goods, id="legacy", company_id="co-40217"),
                dict(self.offer, id="remote", node_id="elsewhere"),
                dict(self.offer, id="self", company_id="vendor"),
                dict(goods, id="fuel", service_kind="depot_fuel", node_id="remote"),
            ]
        )
        report = self.cycle()
        self.assertIn(goods, report["quotations"])
        self.assertEqual(
            report["local_supply"],
            [
                {
                    "listing": "kit",
                    "seller": "vendor",
                    "node": PORT,
                    "listed_price": 95000,
                    "carrier_listings": ["l"],
                    "bookable": False,
                },
                {
                    "listing": "fuel",
                    "seller": "vendor",
                    "node": "remote",
                    "listed_price": 95000,
                    "carrier_listings": [],
                    "bookable": False,
                },
            ],
        )
        self.assertEqual(
            {q["id"] for q in report["routes"][0]["quotes"]}, {"l", "self"}
        )
        self.assertIn("kit · vendor", (self.root / "dashboard.md").read_text())
        rows.remove(goods)
        self.assertEqual([x["listing"] for x in self.cycle()["local_supply"]], ["fuel"])
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db:
            self.assertEqual(
                db.execute(
                    "select count(*) from quotations where json_extract(value,'$.id')='kit'"
                ).fetchone()[0],
                1,
            )

    def test_minimum_and_joint_capacity(self):
        self.contract["terms"]["quantity"] = 6
        self.assertFalse(self.cycle()["routes"][0]["quotes"])
        self.data["/v1/p2p/contracts"]["contracts"].append(
            dict(self.contract, id="d", proposer_id="other")
        )
        r = self.cycle()
        self.assertEqual(r["routes"][0]["tonnes"], 12)
        self.assertEqual(r["routes"][0]["quotes"][0]["freight"], 120000)
        self.offer["capacity"] = 11
        self.assertFalse(self.cycle()["routes"][0]["quotes"])

    def test_hard_stop_sticks(self):
        self.cycle()
        self.header["stream_epoch"] = 11
        self.assertEqual(self.cycle()["status"], "stop")
        self.data.clear()
        self.assertEqual(self.cycle()["status"], "stop")

    def test_wrong_company(self):
        self.data["/v1/company/whoami"]["company_id"] = "other"
        self.assertEqual(self.cycle()["status"], "stop")

    def test_pause_end(self):
        self.health["paused"] = True
        self.assertEqual(self.cycle()["status"], "paused")
        self.health["tick"] = 10080
        self.assertEqual(self.cycle()["status"], "stop")

    def test_interruption_and_history(self):
        rows = self.data.pop("/v1/rfps")
        with self.assertRaises(KeyError):
            self.cycle()
        self.data["/v1/rfps"] = rows
        self.assertEqual(self.cycle()["alerts"], ["c"])
        self.cycle()
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            self.assertEqual(
                db.execute("select count(*) from negotiations").fetchone()[0], 1
            )
        with (self.root / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.cycle()["status"], "busy")

    def test_cost_basis(self):
        bp = {
            "import_cost": 100000,
            "stages": [
                {"propellant": "methalox", "propellant_mass_t": 100},
                {"propellant": "hydrolox", "propellant_mass_t": 100},
            ],
        }
        costs = self.f.costs(self.data["/v1/catalog"], bp)
        self.assertEqual(costs["build"], 93000)
        self.assertEqual(costs["subtotal"], 123280.23)
        self.assertEqual(costs["fuel_mid"], 27920)
        self.assertEqual(costs["fuel"], 30280.23)

    def test_cheaper_build_can_lose_after_fuel(self):
        catalog = self.data["/v1/catalog"]
        catalog["earth_spaceports"].append(
            {"id": "remote", "manufacturing_cost_mult": 0.91}
        )
        catalog["spot_prices_by_hub"]["remote"] = {"lox": 300, "lch4": 400}
        bp = {
            "import_cost": 100000,
            "stages": [{"propellant": "methalox", "propellant_mass_t": 100}],
        }
        self.assertTrue(hasattr(self.f, "site_comparison"))
        ranked = self.f.site_comparison(catalog, bp)
        self.assertEqual([r["site"] for r in ranked], [PORT, "remote"])
        self.assertEqual(ranked[1]["build"], 91000)
        self.assertGreater(ranked[1]["fuel"], 34000)

    def test_cost_floor_and_missing_costs(self):
        parts = {
            "vehicle": 20,
            "fuel": 10,
            "insurance": 10,
            "landing": 10,
            "qualification": 10,
            "logistics": 10,
            "failure": 10,
        }
        r = self.f.position(parts, 100, 5, 2)
        self.assertEqual(
            (r["floor"], r["target"], r["profit"], r["max_carrier"]), (100, 112, 20, 30)
        )
        self.assertFalse(self.f.position(parts, 99, 5, 2)["clears_floor"])
        self.assertIsNone(self.f.position(dict(parts, insurance=None), 100, 5, 2))

    def test_realized_only_once(self):
        self.cycle()
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            for row in [
                ("p", "payment", "buyer", 5000002000),
                ("e", "expense", "vendor", 2000),
                ("i", "internal", US, 900),
            ]:
                db.execute("insert or ignore into entries values(?,?,?,?)", row)
                db.execute("insert or ignore into entries values(?,?,?,?)", row)
        r = self.cycle()
        self.assertEqual(r["metrics"]["profit"], 50000000)
        self.assertEqual(r["metrics"]["internal_savings"], 9)
        self.assertEqual(r["status"], "stop")

    def test_legacy_and_sibling_evidence(self):
        self.offer.update(
            company_id="co-40217", description="Seeking shared launch quotes"
        )
        with (
            closing(sqlite3.connect(self.root / "bnlrareearths.sqlite")) as db,
            db,
        ):
            db.execute("create table desk(id integer, raw text)")
            db.execute(
                """insert into desk values(1,'{"company":"co-36910","tick":4999,"market":{"freight_requests":["draft"]}}')"""
            )
        self.assertTrue(hasattr(self.f, "division_records"))
        self.assertEqual(
            self.f.division_records(self.root)["RareEarths"]["freight_requests"],
            ["draft"],
        )
        report = self.cycle()
        self.assertEqual(report["suppliers"], [])
        self.assertEqual(len(report["leads"]), 1)
        self.assertIn("profit", (self.root / "dashboard.md").read_text())

    def test_operator_stop_without_network(self):
        self.data.clear()
        self.assertEqual(
            self.f.run(self.root, self.data.__getitem__, None, True)["status"], "stop"
        )
        self.assertEqual(self.cycle()["status"], "stop")

    def test_orbital_offer_excludes_earth_costs(self):
        self.contract["terms"]["from_node"] = "leo_freeflyer"
        self.contract["payment"] = 1
        route = self.cycle()["routes"][0]
        self.assertIsNone(route["build_fuel_per_t"])
        self.assertEqual(route["max_total_cost"], 0.80)
        self.assertEqual(route["target_total_cost"], 0.71)

    def test_sales_pitches_do_not_become_freight_requests(self):
        self.offer["description"] = "Ascent software needs Heavy-A design"
        self.data["/v1/comms"]["messages"] = [
            {"sender_id": "pad", "body": "Where do you need a landing pad?"},
            {"sender_id": "prospect", "body": "Seeking shared launch quotes for 9.8t"},
            {
                "sender_id": "advertiser",
                "body": "Subscribe for ads",
                "recipient_id": US,
            },
        ]
        self.assertEqual(
            {m.get("sender_id") for m in self.cycle()["leads"]}, {"buyer", "prospect"}
        )

    def test_mission_specific_pricing(self):
        self.assertTrue(hasattr(self.f, "screen_load"))
        r = self.f.screen_load(10, 200000, [self.offer])
        self.assertEqual(r["vehicle_fuel_per_t"], 20000)
        self.assertEqual(r["carrier_scenarios"][0]["target_before_extras"], 140000)
        self.assertFalse(
            self.f.screen_load(9, 200000, [self.offer])["carrier_scenarios"]
        )

    def test_authorized_checkpoint_only(self):
        self.cycle()
        self.header["stream_epoch"] = 12
        self.assertEqual(self.cycle()["status"], "stop")
        self.assertTrue(hasattr(self.f, "resume"))
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            self.assertFalse(self.f.resume(db, 12))
            db.execute("update cycles set tick=4726,seq=5519")
            self.assertFalse(self.f.resume(db, 11))
            self.assertTrue(self.f.resume(db, 12))
        self.header.update(current_tick=5600, latest_seq=6900)
        for item in self.data.values():
            if "tick" in item:
                item["tick"] = 5600
            if "current_tick" in item:
                item.update(current_tick=5600, latest_seq=6900)
        self.assertEqual(self.cycle()["epoch"], 12)
        self.assertEqual(self.cycle()["status"], "read-only")
        self.header["stream_epoch"] = 13
        self.assertEqual(self.cycle()["status"], "stop")

    def test_reviewed_stream_restart_preserves_sales_and_stop_guards(self):
        self.test_authorized_checkpoint_only()
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db, db:
            db.execute("update cycles set tick=6414,seq=7979 where tick=5600")
            db.execute("insert into entries values('fill','payment','buyer',1800000)")
            self.assertFalse(self.f.resume(db, 12))
        self.header.update(current_tick=6430, latest_seq=8105)
        for item in self.data.values():
            if "tick" in item:
                item["tick"] = 6430
            if "current_tick" in item:
                item.update(current_tick=6430, latest_seq=8105)

        def restart():
            return self.f.run(
                self.root, self.data.__getitem__, lambda: self.header, restart=13
            )

        self.health["world_id"] = "other"
        with self.assertRaises(RuntimeError):
            restart()
        self.health["world_id"] = "cislunar_nea"
        self.header["latest_seq"] = 7978
        with self.assertRaises(RuntimeError):
            restart()
        self.header["latest_seq"] = 8105
        result = restart()
        self.assertEqual(result["epoch"], 13)
        self.assertEqual(result["metrics"]["profit"], 18000)
        self.assertEqual(self.cycle()["status"], "read-only")

    def test_outreach_interrupted_once(self):
        self.cycle()
        self.assertTrue(hasattr(self.f, "inquiry_once"))
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db:
            with self.assertRaises(TimeoutError):
                self.f.inquiry_once(
                    db,
                    "co-36918",
                    "Return",
                    "Quote?",
                    lambda body: (_ for _ in ()).throw(TimeoutError()),
                )
            self.assertEqual(
                self.f.inquiry_once(
                    db,
                    "co-36918",
                    "Return",
                    "Quote?",
                    lambda body: self.fail("duplicate"),
                )["status"],
                "unconfirmed",
            )
            for who in ("co-40217", US, None):
                with self.assertRaises(ValueError):
                    self.f.inquiry_once(
                        db,
                        who,
                        "Return",
                        "Quote?",
                        lambda body: self.fail("bad recipient"),
                    )

            def submit(body):
                self.assertEqual(
                    body["actions"],
                    [
                        {
                            "kind": "send_comms",
                            "recipient_id": "co-38537",
                            "topic": "Launch",
                            "body": "Rate?",
                        }
                    ],
                )
                return {"queued": 1, "company_id": US}

            self.assertEqual(
                self.f.inquiry_once(db, "co-38537", "Launch", "Rate?", submit)[
                    "status"
                ],
                "queued",
            )

    def test_funded_wholesale_ceiling(self):
        bid = {
            "id": "bid",
            "side": "buy",
            "company_id": "buyer",
            "escrowed_cash": 2000,
            "commodity": "lox",
            "remaining_qty": 2,
            "limit_price": 1000,
            "expires_tick": 5030,
            "node_id": "leo_return",
        }
        ask = dict(
            bid,
            id="ask",
            side="sell",
            company_id="seller",
            escrowed_cash=0,
            limit_price=600,
            remaining_qty=1.5,
            node_id="leo_freeflyer",
        )
        book = self.data["/v1/market/orderbook"]
        book.update(
            clearing_fee_bps=50,
            orders=[
                bid,
                ask,
                dict(ask, id="old", expires_tick=5000),
                dict(ask, id="sibling", company_id=US),
                dict(ask, id="legacy", company_id="co-40217"),
                dict(ask, id="wash", company_id="buyer"),
            ],
        )
        r = self.cycle()
        self.assertIn("sourcing", r)
        (row,) = r["sourcing"]
        self.assertEqual(row["max_source_per_t_before_extras"], 792.03)
        self.assertEqual(row["target_source_per_t_before_extras"], 707.17)
        (quote,) = row["suppliers"]
        self.assertEqual(quote["tonnes"], 1.5)
        self.assertEqual(quote["max_other_costs"], 289.5)
        self.assertTrue(quote["requires_transport"])
        self.assertFalse(quote["bookable"])
        bid["escrowed_cash"] = 1999
        self.assertFalse(self.cycle()["funded_goods_bids"])
        self.assertFalse(self.cycle()["sourcing"])

    def test_partial_fill_roundoff_never_quotes_more_than_escrow(self):
        bid = {
            "id": "ord-62404",
            "company_id": "buyer",
            "side": "buy",
            "node_id": "leo_return",
            "commodity": "avionics",
            "remaining_qty": 0.30500000000000016,
            "limit_price": 33500,
            "escrowed_cash": 10217.50,
            "expires_tick": 7042,
        }
        ask = dict(
            bid,
            id="supply",
            side="sell",
            company_id="seller",
            remaining_qty=1,
            limit_price=12000,
        )
        self.data["/v1/market/orderbook"].update(orders=[bid, ask], clearing_fee_bps=50)
        r = self.cycle()
        self.assertEqual(len(r["funded_goods_bids"]), 1)
        self.assertEqual(r["funded_goods_bids"][0]["remaining_qty"], 0.305)
        self.assertEqual(r["sourcing"][0]["suppliers"][0]["tonnes"], 0.305)
        self.assertEqual(bid["remaining_qty"], 0.30500000000000016)
        for short in (10217.49, 10217.499999, 0, float("inf")):
            bid["escrowed_cash"] = short
            self.assertFalse(self.cycle()["funded_goods_bids"])

    def test_no_margin_from_unpriced_fees(self):
        self.data["/v1/market/orderbook"]["orders"] = [
            {
                "id": "b",
                "side": "buy",
                "company_id": "buyer",
                "escrowed_cash": 1000,
                "commodity": "lox",
                "remaining_qty": 1,
                "limit_price": 1000,
                "expires_tick": 5030,
                "node_id": "leo_return",
            }
        ]
        self.assertEqual(self.cycle().get("sourcing"), [])

    def test_repeat_buyers_are_distinct_ticks_not_multiple_fills_or_replay(self):
        trade = {
            "buyer_id": "buyer",
            "seller_id": "seller",
            "commodity": "metals",
            "node_id": "leo_return",
            "quantity": 3,
            "price": 600,
            "tick": 4980,
            "id": "trd-1",
        }
        book = self.data["/v1/market/orderbook"]
        book["recent_trades"] = [
            trade,
            dict(trade, id="trd-2", seller_id="second"),
            dict(trade, id="trd-3", buyer_id=US),
            dict(trade, id="trd-4", seller_id="co-40217"),
        ]
        report = self.cycle()
        self.assertIn("buyer_history", report)
        (row,) = report["buyer_history"]
        self.assertEqual(row["purchase_ticks"], 1)
        self.assertEqual(row["tonnes"], 6)
        book["recent_trades"] = [
            trade,
            dict(trade, id="trd-5", tick=4994, quantity=2, price=580),
        ]
        self.cycle()
        book["recent_trades"] = []
        report = self.cycle()
        (row,) = report["buyer_history"]
        self.assertEqual(
            (row["purchase_ticks"], row["tonnes"], row["avg_per_t"]), (2, 8, 595)
        )
        self.assertEqual(report["metrics"]["gross_external_revenue"], 0)
        self.assertEqual(report["metrics"]["active_customers"], 0)

    def test_return_procurement_screen_uses_winning_ask_and_live_provenance(self):
        award = {
            "id": "lot",
            "release_tick": 4000,
            "bid_deadline_tick": 4500,
            "deadline_tick": 5900,
            "kind": "commodity_delivery",
            "commodity": "thorium_isotopes",
            "quantity": 7,
            "target_node": "earth",
            "awarded_bidders": {"winner": 980000},
            "winners": [],
            "payout": 1200000,
        }
        offer = {
            "id": "lot-1",
            "node_id": "llo_depot",
            "company_id": "supplier",
            "side": "sell",
            "commodity": "thorium_isotopes",
            "limit_price": 90000,
            "remaining_qty": 10,
            "escrowed_provenance": 10,
            "expires_tick": 5500,
        }
        self.data["/v1/rfps"]["rfps"] = [award]
        self.data["/v1/market/orderbook"].update(
            clearing_fee_bps=50,
            orders=[
                offer,
                dict(offer, company_id="winner"),
                dict(offer, company_id=US),
                dict(offer, expires_tick=4999),
            ],
        )
        report = self.cycle()
        self.assertIn("return_quotes", report)
        (row,) = report["return_quotes"]
        self.assertEqual(row["purchase_with_fee"], 633150)
        self.assertEqual(row["target_room"], 66850)
        self.assertEqual(row["max_room"], 150850)
        self.assertFalse(row["bookable"])
        self.assertFalse(report["metrics"]["gross_external_revenue"])
        offer["escrowed_provenance"] = 6
        self.assertFalse(self.cycle()["return_quotes"])
        offer["escrowed_provenance"] = 10
        award["winners"] = ["winner"]
        self.assertFalse(self.cycle()["return_quotes"])

    def test_shared_credit_separate_from_freight_liabilities(self):
        self.data["/v1/leaderboard"]["leaderboard"] = [
            {"score": {"company_id": US, "credit_debt": 2442309.52}}
        ]
        self.assertEqual(self.cycle()["metrics"]["outstanding_liabilities"], 0)
        self.assertIn("2,442,309.52", (self.root / "dashboard.md").read_text())

    def test_return_resale_requires_provenance_and_counts_impact_and_fees(self):
        offer = {
            "id": "moon",
            "company_id": "miner",
            "node_id": "llo_depot",
            "side": "sell",
            "commodity": "refined_rare",
            "limit_price": 40000,
            "remaining_qty": 5,
            "escrowed_provenance": 5,
            "expires_tick": 5200,
        }
        book = self.data["/v1/market/orderbook"]
        book.update(
            clearing_fee_bps=50,
            orders=[
                offer,
                dict(offer, id="legacy", company_id="co-40217"),
                dict(offer, id="bnl", company_id=US),
                dict(offer, id="expired", expires_tick=5000),
                dict(offer, id="no-proof", escrowed_provenance=0),
            ],
            macro_economy={
                "sectors": {
                    "rare_metals": {"demand_capacity": 65, "tick_world_supply": 0}
                }
            },
        )
        report = self.cycle()
        self.assertIn("resale", report)
        (row,) = report["resale"]
        self.assertEqual(row["purchase"], 201000)
        self.assertEqual(row["earth_gross"], 285422.46)
        self.assertEqual(row["max_delivered_cost"], 228337.96)
        self.assertEqual(row["target_room"], 2873.18)
        self.assertFalse(row["bookable"])
        self.assertEqual(report["metrics"]["profit"], 0)
        offer["limit_price"] = 58000
        self.assertLess(self.cycle()["resale"][0]["max_room"], 0)
        del book["macro_economy"]
        self.assertFalse(self.cycle()["resale"])
