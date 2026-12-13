import json
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ground import orchestrator


class RevenueAlerts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.root = self.cache / "orchestrator"
        self.root.mkdir()
        self.now = datetime.now(UTC)

    def sample(
        self,
        seconds,
        tick,
        pharma,
        utility=0,
        satellite=0,
        ledger_tick=None,
        profit=None,
    ):
        data = {
            "as_of": (self.now - timedelta(seconds=seconds)).isoformat(),
            "company": "co-36910",
            "tick": tick,
            "channels": {
                "utility_revenue": utility,
                "beamed_power_revenue_usd": satellite,
                "orbital_compute_revenue_usd": 0,
            },
            "desks": {name: {"ledger": None} for name in orchestrator.DESKS},
        }
        data["desks"]["Pharma"]["ledger"] = {
            "tick": ledger_tick or tick,
            "revenue": pharma,
            "profit": profit,
        }
        with (self.root / "history.jsonl").open("a") as out:
            print(json.dumps(data), file=out)
        (self.root / "latest.json").write_text(json.dumps(data))

    def check_alerts(self, *args):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "ground.double_down",
                "--cache",
                str(self.cache),
                *args,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_immediate_increase_routes_only_to_earning_desks(self):
        self.sample(500, 100, 20, 30, 1)
        self.sample(120, 250, 25, 40, 3)
        self.sample(0, 298, 25, 40, 3)
        result = self.check_alerts()
        self.assertEqual(set(result["double_down"]), {"Pharma", "Satellites"})
        self.assertEqual(result["double_down"]["Pharma"]["usd"], 5)
        self.assertEqual(result["double_down"]["Satellites"]["usd"], 2)
        self.assertEqual(result["verify_ground_usd"], 10)

    def test_old_baseline_stale_ledger_and_reset_do_not_trigger(self):
        self.sample(610, 10, 0)
        self.sample(120, 250, 100, 40, 8, ledger_tick=20)
        self.sample(0, 298, 110, 40, 1)
        self.assertEqual(self.check_alerts()["double_down"], {})

    def test_acknowledgment_survives_restart_and_allows_new_income_after_cooldown(self):
        self.sample(120, 100, 1)
        self.sample(0, 148, 3)
        self.check_alerts("--ack", "Pharma")
        self.sample(0, 149, 5)
        self.assertEqual(self.check_alerts()["double_down"], {})
        ack = self.root / "acknowledged.json"
        ack.write_text(
            json.dumps({"Pharma": (self.now - timedelta(seconds=601)).isoformat()})
        )
        # Advance the history by the same ten minutes as the acknowledgment.
        history = self.root / "history.jsonl"
        rows = [json.loads(line) for line in history.read_text().splitlines()]
        for row in rows:
            row["as_of"] = (
                datetime.fromisoformat(row["as_of"]) - timedelta(seconds=601)
            ).isoformat()
        history.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.sample(120, 342, 5)
        self.sample(0, 390, 12)
        self.assertEqual(self.check_alerts()["double_down"]["Pharma"]["usd"], 7)

    def test_missing_or_stale_report_suspends_delivery(self):
        self.sample(800, 10, 1)
        self.sample(650, 70, 2)
        self.assertEqual(self.check_alerts()["status"], "stale")
        (self.root / "latest.json").unlink()
        self.assertEqual(self.check_alerts()["status"], "unavailable")

    def test_rare_earths_counts_only_own_confirmed_sales(self):
        import sqlite3
        from contextlib import closing

        self.sample(120, 100, 0)
        self.sample(0, 148, 0)
        with closing(sqlite3.connect(self.cache / "bnlrareearths.sqlite")) as db, db:
            db.execute("create table desk(id,raw)")
            db.execute(
                "insert into desk values(1,?)",
                (json.dumps({"company": "co-36910", "fills": ["s"], "run": 1}),),
            )
            db.execute("create table packets(run,tick,kind,raw)")
            for ref in ("s", "other"):
                sale = {
                    "id": ref,
                    "seller_id": "co-36910",
                    "buyer_id": "buyer",
                    "quantity": 2,
                    "price": 3,
                }
                db.execute(
                    "insert into packets values(1,120,'order_fill',?)",
                    (json.dumps({"data": sale}),),
                )
        self.assertEqual(self.check_alerts()["double_down"]["RareEarths"]["usd"], 6)

    def test_first_profitable_full_window_fixes_independent_target(self):
        self.sample(1200, 100, 0, profit=40)
        self.sample(600, 340, 5, profit=42)
        self.sample(120, 532, 5, profit=42)
        self.sample(0, 580, 300, profit=252)
        result = self.check_alerts()
        self.assertIn("profit_10m", result)
        goal = result["profit_10m"]["Pharma"]
        self.assertEqual(goal["baseline_usd"], 2)
        self.assertEqual(goal["target_usd"], 200)
        self.assertEqual(goal["current_usd"], 210)
        self.assertEqual(goal["multiple"], 105)
        self.assertTrue(goal["reached"])
        self.assertIsNone(result["profit_10m"]["Ground"]["target_usd"])
        self.assertIn("100", result["double_down"]["Pharma"]["instruction"])

    def test_losses_never_form_baseline_and_revenue_alone_cannot_hit_target(self):
        self.sample(1200, 100, 0, profit=20)
        self.sample(600, 340, 100, profit=10)
        self.sample(0, 580, 200, profit=10)
        goal = self.check_alerts().get("profit_10m", {}).get("Pharma")
        self.assertIsNotNone(goal)
        self.assertIsNone(goal["target_usd"])
        self.assertFalse(goal["reached"])

    def test_partial_or_stale_profit_cannot_set_goal(self):
        self.sample(601, 100, 0, profit=2, ledger_tick=1)
        self.sample(120, 292, 10, profit=4)
        self.sample(0, 340, 14, profit=6)
        self.assertIsNone(
            self.check_alerts()
            .get("profit_10m", {})
            .get("Pharma", {})
            .get("target_usd", "missing")
        )

    def test_ground_verified_costs_can_establish_net_without_using_shared_utility(self):
        self.sample(600, 100, 0, utility=999)
        self.sample(120, 292, 0, utility=1000)
        self.sample(0, 340, 0, utility=1999)
        self.check_alerts("--record", "Ground", "100", "100", "60")
        self.check_alerts("--record", "Ground", "292", "100", "60")
        result = self.check_alerts("--record", "Ground", "340", "140", "90")
        self.assertEqual(result["profit_10m"]["Ground"]["target_usd"], 1000)
        self.assertEqual(result["double_down"]["Ground"]["usd"], 40)
        self.assertEqual(result["verify_ground_usd"], 0)
        self.assertEqual(
            self.check_alerts()["profit_10m"]["Ground"]["baseline_usd"], 10
        )
