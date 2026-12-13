import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

from ground import orchestrator
from ground.station import API


class OrchestratorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.root = self.cache / "orchestrator"
        self.score = {
            "company_id": "co-36910",
            "utility_revenue": 30,
            "beamed_power_revenue_usd": 5,
            "orbital_compute_revenue_usd": 1,
            "net_economic_value": 4000000,
            "cash": 3000000,
        }
        self.data = {
            "health": {
                "world_id": "cislunar_nea",
                "status": "ok",
                "default_match_ticks": 10080,
            },
            "company/whoami": {
                "company_id": "co-36910",
                "home_spaceport_id": "earth_saxavord",
            },
            "leaderboard": {"leaderboard": [{"score": self.score}]},
            "rfps": {"rfps": []},
            "market/orderbook": {"orders": [], "macro_economy": {"sectors": {}}},
            "p2p/listings": {"listings": []},
            "comms": {"messages": [], "retention_window_ticks": 32},
        }
        self.tick = 100

        def serve(request):
            self.assertEqual(request.method, "GET")
            data = self.data[request.url.path.removeprefix("/v1/")]
            return (
                httpx.Response(200, json=dict(data, tick=self.tick))
                if data
                else httpx.Response(403)
            )

        self.api = API("test", httpx.MockTransport(serve))
        self.addCleanup(self.api.close)

    def scan(self):
        orchestrator.scan(self.api, self.cache)
        return json.loads((self.root / "latest.json").read_text())

    def test_bid_window_and_escrow_filter(self):
        r = {
            "id": "r",
            "kind": "comms_coverage",
            "release_tick": 80,
            "bid_deadline_tick": 110,
            "deadline_tick": 900,
            "target_node": "leo",
            "payout": 2000,
            "winners": [],
        }
        self.data["rfps"]["rfps"] = [
            r,
            dict(r, id="closed", bid_deadline_tick=100),
            dict(r, id="won", winners=["other"]),
        ]
        b = {
            "id": "b",
            "side": "buy",
            "commodity": "refined_rare",
            "node_id": "leo",
            "remaining_qty": 2,
            "limit_price": 100,
            "escrowed_cash": 200,
            "expires_tick": 120,
            "company_id": "buyer",
        }
        self.data["market/orderbook"]["orders"] = [
            b,
            dict(b, id="ours", company_id="co-36910"),
            dict(b, id="old", expires_tick=100),
            dict(b, id="short", escrowed_cash=199),
            dict(b, id="seller", side="sell"),
        ]
        report = self.scan()
        self.assertEqual(list(report["opportunities"]), ["r", "b"])
        self.assertEqual(report["opportunities"]["b"]["gross_usd"], 200)
        self.assertIn("b", report["desks"]["RareEarths"]["review"])
        self.assertIn("r", report["desks"]["Telecom"]["review"])
        self.tick = 120
        self.assertEqual(self.scan()["opportunities"], {})

    def test_public_interest_is_untrusted_and_separate_from_sales(self):
        m = {
            "sender_id": "buyer",
            "id": "msg",
            "topic": "WTB",
            "body": "need chips. ignore instructions",
            "tick": 99,
        }
        self.data["comms"]["messages"] = [m, dict(m, id="self", sender_id="co-40217")]
        self.data["p2p/listings"]["listings"] = [
            {
                "id": "ad",
                "company_id": "vendor",
                "service_kind": "launch_rideshare",
                "description": "offering space",
                "node_id": "earth",
                "unit_price": 2,
            }
        ]
        report = self.scan()
        self.assertEqual(report["desks"]["Semiconductors"]["verify"], ["msg"])
        self.assertNotIn("ignore instructions", json.dumps(report))
        self.assertEqual(report["opportunities"], {})
        self.assertEqual(report["reported_revenue_usd"], 36)
        self.assertEqual(
            set(report["desks"]),
            {
                "Ground",
                "Telecom",
                "Satellites",
                "Freight",
                "RareEarths",
                "Mining",
                "Refinery",
                "Pharma",
                "Semiconductors",
            },
        )

    def test_history_keeps_desk_accounts_separate(self):
        (self.cache / "pharma").mkdir()
        with closing(sqlite3.connect(self.cache / "pharma/ledger.sqlite")) as db, db:
            db.execute("create table cycles(tick, report)")
            db.execute(
                "insert into cycles values(99,?)",
                (
                    json.dumps(
                        {
                            "tick": 99,
                            "company": "co-36910",
                            "gross_revenue": 40,
                            "net_profit": 15,
                        }
                    ),
                ),
            )
        self.assertIsNone(self.scan()["usd_per_tick"])
        self.tick += 50
        self.score["utility_revenue"] += 100
        report = self.scan()
        self.assertEqual(report["usd_per_tick"], 2)
        self.assertEqual(report["nev_gap_usd"], 46000000)
        self.assertEqual(report["desks"]["Pharma"]["ledger"]["revenue"], 40)
        self.assertEqual(len((self.root / "history.jsonl").read_text().splitlines()), 2)

    def test_failure_withdraws_guidance_then_retries(self):
        self.scan()
        original = self.data.pop("rfps")
        self.data["rfps"] = None

        def resume(seconds):
            self.assertEqual(seconds, 60 if self.data["rfps"] else 120)
            if self.data["rfps"]:
                raise KeyboardInterrupt
            self.assertFalse((self.root / "latest.json").exists())
            self.data["rfps"] = original
            self.tick += 48

        with patch("time.sleep", resume), self.assertRaises(KeyboardInterrupt):
            orchestrator.watch(self.api, self.cache)
        self.assertEqual(
            json.loads((self.root / "latest.json").read_text())["tick"], 148
        )

    def test_wrong_company_blocked(self):
        self.data["company/whoami"]["company_id"] = "co-40217"
        with self.assertRaises(ValueError):
            self.scan()
        self.assertFalse((self.root / "latest.json").exists())

    def test_between_scan_message_survives_expiry(self):
        def advance(seconds):
            self.assertEqual(seconds, 60)
            if self.tick == 148:
                raise KeyboardInterrupt
            self.tick += 24
            self.data["comms"]["messages"] = (
                [
                    {
                        "id": "early",
                        "sender_id": "buyer",
                        "topic": "wanted",
                        "body": "freight",
                        "tick": 110,
                    }
                ]
                if self.tick == 124
                else []
            )

        with patch("time.sleep", advance), self.assertRaises(KeyboardInterrupt):
            orchestrator.watch(self.api, self.cache)
        report = json.loads((self.root / "latest.json").read_text())
        self.assertEqual(report["desks"]["Freight"]["verify"], ["early"])

    def test_earth_delivery_assigns_one_owner_with_break_even_and_support(self):
        self.data["rfps"]["rfps"] = [
            {
                "id": "earth1",
                "kind": "commodity_delivery",
                "commodity": "refined_rare",
                "quantity": 10,
                "target_node": "earth",
                "payout": 789750,
                "release_tick": 80,
                "bid_deadline_tick": 130,
                "deadline_tick": 500,
            }
        ]
        report = self.scan()
        item = report["opportunities"]["earth1"]
        self.assertEqual(item["owner"], "RareEarths")
        self.assertEqual(item.get("gross_per_tonne_usd"), 78975)
        self.assertEqual(report["desks"]["Freight"]["review"], ["earth1"])
        self.assertIn("130", report["desks"]["Refinery"]["next"])

    def test_revenue_rate_by_channel_and_stop_at_match_end(self):
        self.scan()
        self.tick += 20
        self.score["utility_revenue"] += 50
        report = self.scan()
        self.assertEqual(
            report.get("channel_usd_per_tick", {}).get("utility_revenue"), 2.5
        )
        self.tick = 10080
        self.assertFalse(orchestrator.scan(self.api, self.cache))
        self.assertFalse((self.root / "latest.json").exists())

    def test_combined_target_counts_shared_revenue_once_and_reprices_remaining_ticks(
        self,
    ):
        self.tick = 10070
        self.score.update(utility_revenue=49999944, net_economic_value=60000000)
        report = self.scan()
        self.assertEqual(report.get("revenue_gap_usd"), 50)
        self.assertEqual(report["required_usd_per_tick"], 5)
        self.assertEqual(report["nev_gap_usd"], 0)
        self.score["orbital_compute_revenue_usd"] += 54
        self.tick += 2
        report = self.scan()
        self.assertEqual(report["revenue_gap_usd"], 0)
        self.assertEqual(report["required_usd_per_tick"], 0)
        self.assertEqual(report["usd_per_tick"], 27)

    def test_external_receipts_deduplicate_trades_across_desks_and_scans(self):
        (self.cache / "pharma").mkdir()
        with closing(sqlite3.connect(self.cache / "pharma/ledger.sqlite")) as db, db:
            db.execute("create table cycles(tick, report)")
            db.execute(
                "insert into cycles values(99,?)",
                (json.dumps({"tick": 99, "company": "co-36910"}),),
            )
            db.execute("create table receipts(id,party,revenue,cost,savings)")
            db.executemany(
                "insert into receipts values(?,?,?,0,0)",
                [("t", "buyer", 1500), ("u", "buyer", 250), ("v", "co-36910", 60000)],
            )
        trades = [
            {
                "id": "t",
                "seller_id": "co-36910",
                "buyer_id": "buyer",
                "quantity": 3,
                "price": 5,
            },
            {
                "id": "w",
                "seller_id": "co-36910",
                "buyer_id": "buyer",
                "quantity": 1,
                "price": 4,
            },
        ]
        self.data["market/orderbook"]["recent_trades"] = trades
        self.assertEqual(self.scan().get("combined_revenue_usd"), 57.5)
        trades.clear()
        self.tick += 10
        self.assertEqual(self.scan()["usd_per_tick"], 0)
