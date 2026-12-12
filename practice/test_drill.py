"""Black-box tests of the operator entry point."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

CLI = Path(__file__).with_name("drill.py")


def run(*args):
    output = subprocess.check_output([sys.executable, str(CLI), *args], text=True)
    return json.loads(output)


class DrillTests(unittest.TestCase):
    def test_replay(self):
        report = run("replay")
        self.assertEqual(report["status"], "complete")
        self.assertEqual((report["duplicates"], report["restarts"]), (1, 1))
        self.assertEqual(report["orders"], {"A/order-1": "receipt observed", "A/order-2": "queued"})
        timeline = report["timeline"]
        self.assertTrue(any(row["recoverable"] == [2] for row in timeline))
        recovered = next(row for row in timeline if row["card"] == ["packet", 2, "telemetry"])
        self.assertEqual(recovered["recoverable"], [])
        self.assertEqual(timeline[-3]["expired"], [4, 5, 6])
        self.assertEqual(timeline[-1]["expired"], [])
        self.assertIn("A", report["epochs"])
        self.assertEqual(report["epochs"]["B"]["packets"]["1"], "telemetry")

    def test_faults(self):
        for case, reason in [("conflict", "conflicting duplicate"), ("rollback", "head rollback")]:
            with self.subTest(case=case):
                self.assertIn(reason, run("replay", "--case", case)["status"])

    def test_cash(self):
        report = run("investment")
        self.assertEqual(report["base"]["payback_productive_ticks"], 84)
        self.assertEqual(report["base"]["gain_over_hold"], 200)
        self.assertEqual(report["downside"]["gain_over_hold"], -200)
        self.assertEqual(report["decision"], "hold")
        args = ["investment", "--cash", "1500", "--pending", "300", "--reserve", "400", "--downside", "12"]
        self.assertEqual(run(*args)["max_new_spend"], 800)
        self.assertEqual(run(*args)["decision"], "hold")
        self.assertEqual(run(*args, "--cost", "800")["decision"], "consider candidate")

    def test_claims(self):
        self.assertEqual(run("claim", "order-1")["synthetic_evidence_ids"], ["A/3"])
        self.assertEqual(run("claim", "order-2")["verdict"], "missing evidence")
        self.assertEqual(run("claim", "order-1", "--epoch", "B")["verdict"], "missing evidence")
        self.assertEqual(run("claim", "orbit", "--scope", "live")["verdict"], "unsupported live claim")

    def test_doctor(self):
        self.assertTrue(run("doctor")["practice_ready"])

    def test_invalid_input(self):
        process = subprocess.run([sys.executable, str(CLI), "investment", "--reserve", "-2"],
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 2)


if __name__ == "__main__":
    unittest.main()
