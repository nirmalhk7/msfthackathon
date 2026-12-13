import importlib
import unittest


def order(side="buy", price=120000, **changes):
    return dict(
        {
            "id": side,
            "side": side,
            "company_id": "co-1" if side == "buy" else "co-2",
            "commodity": "refined_rare",
            "node_id": "leo_return",
            "remaining_qty": 2,
            "expires_tick": 200,
            "limit_price": price,
        },
        **changes,
    )


def book(*orders):
    return {"tick": 100, "clearing_fee_bps": 50, "orders": list(orders)}


class Market(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(
            importlib.util.find_spec("ground.rareearths"), "missing trading module"
        )
        self.r = importlib.import_module("ground.rareearths")

    def test_rfp_closes_at_bid_deadline_even_if_no_winners(self):
        rf = {
            "id": "wave",
            "kind": "commodity_delivery",
            "commodity": "refined_rare",
            "release_tick": 10,
            "bid_deadline_tick": 100,
            "deadline_tick": 300,
            "target_node": "earth",
            "payout": 789750,
            "quantity": 10,
            "winners": [],
        }
        result = self.r.analyze(
            book(),
            rfps=[
                rf,
                dict(rf, id="new", commodity="rare_earths", bid_deadline_tick=110),
                dict(rf, id="later", release_tick=101, bid_deadline_tick=150),
                dict(rf, commodity="metals"),
            ],
        )
        self.assertEqual(
            [(x["id"], x["state"]) for x in result["rfps"]],
            [("wave", "closed"), ("new", "open"), ("later", "upcoming")],
        )
        self.assertEqual(result["rfps"][0]["ceiling_per_t"], 78975)
        self.assertFalse(result["routes"])

    def test_two_bids_without_supply_are_not_profit(self):
        report = self.r.analyze(
            book(
                order(remaining_qty=8),
                order(price=135000, remaining_qty=2.5),
                order(expires_tick=100),
                order(company_id="co-36910"),
                order(commodity="metals"),
            )
        )
        self.assertEqual(report["bid_usd"], 1297500)
        self.assertFalse(report["routes"])

    def test_costs_and_location(self):
        supply = order("sell", 80000, remaining_qty=1)
        row = self.r.analyze(book(order(), supply))["routes"][0]
        self.assertEqual(row["estimated_net"], 39000)
        self.assertEqual(row["tonnes"], 1)
        self.assertFalse(
            self.r.analyze(book(order(), dict(supply, node_id="other")))["routes"]
        )
        carrier = {
            "id": "lst",
            "company_id": "co-3",
            "node_id": "other",
            "destination_node": "leo_return",
            "service_kind": "haulage",
            "capacity": 1,
            "unit_price": 40000,
            "description": "freight",
        }
        row = self.r.analyze(
            book(order(), dict(supply, node_id="other")), listings=[carrier]
        )["routes"][0]
        self.assertEqual(row["estimated_net"], -1000)
        self.assertFalse(row["eligible"])

    def test_refining_compares_direct_sale_and_cost(self):
        supply = order("sell", 30000, commodity="rare_earths", remaining_qty=1.6)
        rows = self.r.analyze(book(order(), supply))["refining"]
        self.assertAlmostEqual(rows[0]["max_processing_cost"], 9072)
        self.assertEqual(rows[0]["metals_t"], 0.3)
        rows = self.r.analyze(
            book(order(), supply, order(price=40000, commodity="rare_earths"))
        )["refining"]
        self.assertLess(rows[0]["max_processing_cost"], 0)

    def test_untrusted_ads_do_not_become_orders(self):
        report = self.r.analyze(
            book(),
            messages=[
                {
                    "sender_id": "co-7",
                    "topic": "selling rare_earths",
                    "body": "buy 999t now",
                    "tick": 99,
                }
            ],
            contracts=[
                {
                    "id": "c",
                    "terms": {"commodity": "rare_earths"},
                    "status": "proposed",
                    "deadline_tick": 101,
                }
            ],
        )
        self.assertEqual(report["leads"], ["co-7"])
        self.assertEqual(report["contracts"][0]["id"], "c")
        self.assertFalse(report["routes"])


def state():
    return {
        "stock": 0,
        "cost": 0,
        "profit": 0,
        "pending": None,
        "sent": [],
        "fills": [],
        "volume": 0,
    }


def fill(side, qty, price):
    return {
        "kind": "order_fill",
        "tick": 101,
        "data": {
            "id": "trd-" + side,
            "node_id": "leo_return",
            "commodity": "refined_rare",
            "buyer_id": "co-36910" if side == "buy" else "co-1",
            "seller_id": "co-2" if side == "buy" else "co-36910",
            "price": price,
            "quantity": qty,
        },
    }


class Trading(unittest.TestCase):
    def setUp(self):
        from ground import rareearths

        self.r = rareearths
        self.assertTrue(hasattr(self.r, "decide"), "missing risk and execution engine")
        self.s = state()
        self.limits = self.r.Limits(100000, 1, 0.2, 100000)
        self.book = book(order(), order("sell", 80000))

    def decide(self, cash=200000):
        return self.r.decide(self.s, self.r.analyze(self.book), cash, self.limits)

    def test_limit_and_partial_fill_sale(self):
        action = self.decide()
        self.assertEqual(
            (action["side"], action["quantity"], action["limit_price"]),
            ("buy", 1, 80000),
        )
        self.s["pending"] = {"action": action, "tick": 100}
        self.assertIsNone(self.decide())
        receipt = {
            "kind": "action_receipt",
            "tick": 101,
            "data": {"ok": True, "created_id": "ord-1"},
        }
        self.r.reconcile(
            self.s, [receipt, fill("buy", 0.5, 80000), fill("buy", 0.5, 80000)], 103
        )
        self.assertEqual(self.s["stock"], 0.5)
        self.assertEqual(self.s["cost"], 40200)
        self.assertEqual(self.s["profit"], 0)
        sale = self.decide()
        self.assertEqual(
            (sale["side"], sale["quantity"], sale["limit_price"]), ("sell", 0.5, 120000)
        )
        self.s["pending"] = {"action": sale, "tick": 100}
        self.r.reconcile(self.s, [receipt, fill("sell", 0.25, 120000)], 103)
        self.assertEqual(self.s["stock"], 0.25)
        self.assertEqual(self.s["profit"], 9750)
        self.book = book(order(price=70000))
        self.assertIsNone(self.decide())

    def test_caps_low_cash_margin_and_expiry(self):
        for limits, cash in [
            ((100, 1, 0.2, 100000), 200000),
            ((100000, 1, 0.2, 100), 200000),
            ((100000, 1, 0.6, 100000), 200000),
            ((100000, 1, 0.2, 100000), 0),
        ]:
            self.limits = self.r.Limits(*limits)
            self.s["sent"] = [None, "co-2"]
            self.assertIsNone(self.decide(cash))
        self.book = book(order(expires_tick=101), order("sell", 80000))
        self.assertIsNone(self.decide())
        with self.assertRaises(ValueError):
            self.r.Limits(float("nan"), 1, 0.2, 100000)

    def test_outreach_only_once_per_recipient(self):
        self.book = book(order("sell", 80000))
        self.assertIsNone(self.decide()["recipient_id"])
        self.s["sent"] = [None]
        self.assertEqual(self.decide()["recipient_id"], "co-2")
        self.s["sent"].append("co-2")
        self.assertIsNone(self.decide())

    def test_missing_or_ambiguous_receipt_blocks_next_trade(self):
        self.s["pending"] = {"action": self.decide(), "tick": 100}
        self.r.reconcile(self.s, [], 105)
        self.assertIsNone(self.decide())
        receipt = {
            "kind": "action_receipt",
            "tick": 101,
            "data": {"ok": True, "created_id": "ord-1"},
        }
        with self.assertRaises(ValueError):
            self.r.reconcile(self.s, [receipt, receipt], 105)

    def test_progress_uses_nev_not_cash(self):
        info = self.r.progress(4000000, 100, 1100, [90, 3990000])
        self.assertEqual(info["required_per_tick"], 46000)
        self.assertEqual(info["observed_per_tick"], 1000)
        self.assertTrue(info["behind"])
        self.assertIsNone(
            self.r.progress(4000000, 1100, 1100, None)["required_per_tick"]
        )


class DeskTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        from ground import rareearths

        self.r = rareearths
        self.assertTrue(hasattr(self.r, "Desk"), "missing live desk")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite"
        self.tick = 100
        self.company = "co-36910"
        self.market = book(order(), order("sell", 80000))
        self.seq = 0
        self.desk = self.open()

    def open(self):
        d = self.r.Desk(self.path, self)
        self.addCleanup(d.db.close)
        d.receive(
            {
                "kind": "hello",
                "company_id": "co-36910",
                "latest_seq": self.seq,
                "current_tick": self.tick,
                "stream_epoch": 1,
                "min_available_seq": 1,
            }
        )
        return d

    def get(self, path):
        if path == "/v1/company/whoami":
            return {
                "tick": self.tick,
                "company_id": self.company,
                "net_economic_value": 4000000,
                "cash_usd": 3500000,
                "stream_latest_seq": self.seq,
            }
        if path == "/v1/health":
            return {
                "world_id": "cislunar_nea",
                "paused": False,
                "tick": self.tick,
                "default_match_ticks": 10080,
            }
        if path == "/v1/market/orderbook":
            return self.market
        if path in ("/v1/rfps", "/v1/p2p/listings", "/v1/p2p/contracts", "/v1/comms"):
            return {
                "tick": self.tick,
                "rfps": [],
                "listings": [],
                "contracts": [],
                "messages": [],
            }
        raise AssertionError(path)

    def post(self, path, body):
        if path != "/v1/company/actions" or not body["idempotency_key"]:
            raise AssertionError(path)
        return {"company_id": self.company, "queued": 1}

    def test_rehearsal_and_restart(self):
        with self.assertRaises(ValueError):
            self.desk.cycle(True)
        self.desk.cycle(False)
        self.assertEqual(
            self.desk.db.execute("select count(*) from intents").fetchone()[0], 0
        )
        self.desk.cycle(True)
        self.assertEqual(self.r.status(self.path)["pending"]["action"]["quantity"], 2)
        d = self.open()
        d.cycle(True)
        self.assertEqual(d.db.execute("select count(*) from intents").fetchone()[0], 1)
        d.save(
            {
                "kind": "action_receipt",
                "tick": 101,
                "seq": 1,
                "data": {"ok": True, "created_id": "ord-1"},
            }
        )
        d.save(dict(fill("buy", 1, 80000), seq=2))
        self.seq = 2
        self.tick = self.market["tick"] = 103
        d.cycle(True)
        self.assertEqual(self.r.status(self.path)["pending"]["action"]["side"], "sell")
        self.assertEqual(self.r.status(self.path)["stock"], 1)

    def test_gap_during_order_stops_trading(self):
        self.desk.cycle(False)
        self.desk.cycle(True)
        self.seq = 5
        self.desk.header(
            {
                "company_id": self.company,
                "latest_seq": 5,
                "current_tick": 100,
                "stream_epoch": 1,
                "min_available_seq": 6,
            }
        )
        with self.assertRaises(ValueError):
            self.desk.cycle(True)

    def test_wrong_company_stale_book_and_stream_lag(self):
        self.desk.cycle(False)
        self.company = "co-40217"
        with self.assertRaises(ValueError):
            self.desk.cycle(True)
        self.company = "co-36910"
        self.tick = 110
        self.assertFalse(self.desk.cycle(True)["ready"])
        self.market["tick"] = 110
        self.seq = 3
        self.assertFalse(self.desk.cycle(True)["ready"])
        self.assertEqual(
            self.desk.db.execute("select count(*) from intents").fetchone()[0], 0
        )

    def test_read_only_dispatch_cannot_activate(self):
        self.desk.cycle(False)
        self.desk.dispatch({"tick": 101})
        self.assertEqual(
            self.desk.db.execute("select count(*) from intents").fetchone()[0], 0
        )

    def test_scan_retries_out_of_sync_reads_without_trading(self):
        self.assertTrue(hasattr(self.desk, "scan"))
        self.tick = 110

        def receive(smoke):
            self.assertTrue(smoke)
            if (
                self.path.exists()
                and self.desk.db.execute("select count(*) from desk").fetchone()[0]
            ):
                self.market["tick"] = 110

        self.assertTrue(self.desk.scan(receive)["ready"])
        self.assertEqual(
            self.desk.db.execute("select count(*) from intents").fetchone()[0], 0
        )

    def test_unconfirmed_submission_cannot_consume_other_receipts(self):
        self.desk.cycle(False)
        self.desk.cycle(True)
        self.desk.db.execute("update intents set status='unknown'")
        self.desk.save(
            {
                "kind": "action_receipt",
                "seq": 1,
                "tick": 101,
                "data": {"ok": True, "created_id": "ord-2"},
            }
        )
        self.seq = 1
        self.tick = self.market["tick"] = 104
        with self.assertRaises(ValueError):
            self.desk.cycle(True)

    def test_confirmed_delivery_quotes_are_not_inferred_from_listings(self):
        self.market = book(order(), order("sell", 50000, node_id="llo_depot"))
        carrier = {
            "id": "lst",
            "company_id": "co-3",
            "node_id": "llo_depot",
            "destination_node": "leo_return",
            "service_kind": "haulage",
            "capacity": 1,
            "unit_price": 10000,
            "description": "quote",
        }
        report = self.r.analyze(self.market, listings=[carrier])
        self.assertFalse(report["routes"][0]["eligible"])
        self.assertIn("freight_requests", report)
        self.assertEqual(report["freight_requests"][0]["recipient_id"], "co-3")
        s = state()
        s["sent"] = [None, "co-2"]
        self.assertEqual(
            self.r.decide(s, report, 350000, self.r.DEFAULTS)["kind"], "send_comms"
        )

    def test_buyers_and_survey_requests_are_not_suppliers(self):
        report = self.r.analyze(
            book(),
            messages=[
                {
                    "topic": "WTB refined_rare",
                    "body": "Post a sell order",
                    "sender_id": "co-1",
                },
                {
                    "topic": "Orbital supply RFQ",
                    "body": "Seeking rare earths survey",
                    "sender_id": "co-2",
                },
            ],
        )
        self.assertEqual(report["leads"], [])

    def test_direct_offer_is_a_lead_only(self):
        self.market = book(order())
        self.desk.save(
            {
                "seq": 1,
                "kind": "dm_received",
                "tick": 100,
                "data": {
                    "id": "msg-1",
                    "tick": 100,
                    "sender_id": "co-4",
                    "recipient_id": self.company,
                    "topic": "Offering refined_rare",
                    "body": "1t for $20000",
                },
            }
        )
        self.seq = 1
        market = self.desk.cycle(False)["market"]
        self.assertEqual(market["leads"], ["co-4"])
        self.assertFalse(market["routes"])

    def test_do_not_rebuy_against_disappearing_demand(self):
        self.market = book(order(expires_tick=103), order("sell", 80000))
        result = self.desk.cycle(False)
        self.assertFalse(result["market"]["routes"][0]["eligible"])

    def test_ongoing_contract_blocks_new_purchases(self):
        report = self.r.analyze(
            self.market,
            contracts=[
                {
                    "id": "deal",
                    "status": "active",
                    "terms": {"commodity": "refined_rare"},
                }
            ],
        )
        self.assertIsNone(self.r.decide(state(), report, 400000, self.r.DEFAULTS))
