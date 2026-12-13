import json
import tempfile
import unittest
from pathlib import Path

import httpx

import ground.station as gs


def packet(n, kind="telemetry_pulse", **data):
    return {"seq": n, "tick": 100 + n, "kind": kind, "data": data}


def head(latest, low=1, epoch=0, **extra):
    return dict(
        company_id="co-test",
        current_tick=100 + latest,
        latest_seq=latest,
        min_available_seq=low,
        stream_epoch=epoch,
        retention_window_ticks=16,
        **extra,
    )


class Station(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.db"
        self.requests = []
        self.pages = []

        def serve(req):
            self.requests.append(req)
            if self.pages:
                return httpx.Response(200, json=self.pages.pop(0))
            return httpx.Response(503)

        self.api = gs.API("test", transport=httpx.MockTransport(serve))
        self.addCleanup(self.api.close)
        self.open_db()

    def open_db(self):
        self.s = gs.Station(self.path, "co-test", self.api)
        self.addCleanup(self.s.db.close)

    def rows(self, sql):
        return self.s.db.execute(sql).fetchall()

    def test_reconnect(self):
        self.s.receive(head(1, kind="hello"))
        self.s.receive(packet(1))
        self.s.receive(packet(1))
        self.open_db()
        self.assertEqual(self.s.cursor, 1)
        self.pages.extend(
            [
                head(3, packets=[packet(2)], has_more=True),
                head(3, packets=[packet(3)], has_more=False),
            ]
        )
        self.s.receive(packet(3))
        self.assertEqual(
            self.rows("select seq from packets order by seq"), [(1,), (2,), (3,)]
        )
        self.assertEqual(
            [str(r.url) for r in self.requests],
            [
                "https://space-race.durableintel.com/v1/company/stream?after_seq=1&limit=1000",
                "https://space-race.durableintel.com/v1/company/stream?after_seq=2&limit=1000",
            ],
        )

    def test_lag_and_reset(self):
        self.s.receive(head(5, 4, kind="hello"))
        self.pages.append(head(5, 4, packets=[packet(4), packet(5)], has_more=False))
        self.s.receive({"kind": "stream_lagged"})
        self.assertEqual(self.rows("select first,last from gaps"), [(1, 3)])
        for epoch in [0, 2]:
            self.pages.append(head(1, epoch=epoch, packets=[packet(1)], has_more=False))
            self.s.receive(head(1, epoch=epoch, kind="hello"))
            self.assertEqual(self.s.cursor, 1)
        self.assertEqual(self.rows("select count(*) from packets"), [(4,)])
        self.assertEqual(len(self.requests), 3)

    def test_socket(self):
        self.pages.append({"ticket": "wst-abc"})

        class Socket:
            def __enter__(inner):
                return iter([json.dumps(head(1, kind="hello")), json.dumps(packet(1))])

            def __exit__(inner, *args):
                pass

        urls = []
        self.s.session(lambda url, **kw: urls.append(url) or Socket())
        self.assertEqual(
            urls,
            [
                "wss://space-race.durableintel.com/ws/company/stream?ticket=wst-abc&after_seq=0"
            ],
        )
        req = self.requests[0]
        self.assertEqual(
            (
                req.method,
                req.url.path,
                req.headers["authorization"],
                req.headers["accept-encoding"],
            ),
            ("POST", "/v1/company/ws-ticket", "Bearer test", "gzip"),
        )
        self.assertEqual(self.s.cursor, 1)

    def test_observe(self):
        self.s.receive(head(2, kind="hello"))
        self.s.receive(packet(1, "command_queued", command_id="c"))
        self.s.receive(packet(2, "action_receipt", ok=False, summary="failed"))
        self.assertEqual(
            self.s.status()["counts"], {"command_queued": 1, "action_receipt": 1}
        )
        self.assertFalse(self.requests)

    def test_markets(self):
        self.pages.extend([{"tick": 11}] * 4)
        self.s.markets()
        self.assertEqual(
            set(self.rows("select path from snapshots")),
            {
                (p,)
                for p in [
                    "/v1/market/macro",
                    "/v1/market/orderbook",
                    "/v1/rfps",
                    "/v1/p2p/listings",
                ]
            },
        )

    def test_metered_no_retry(self):
        with self.assertRaises(httpx.HTTPStatusError):
            self.api.post("/v1/company/test-stand/flight", {"script": "x"})
        self.assertEqual(len(self.requests), 1)

    def test_once(self):
        self.s.receive(head(0, kind="hello"))
        self.pages.append(
            {"ok": True, "queued": 1, "deduplicated": False, "company_id": "co-test"}
        )
        action = {"kind": "cancel_market_order", "order_id": "o1"}
        self.s.submit("intent", action)
        self.open_db()
        self.s.submit("intent", action)
        self.assertEqual(len(self.requests), 1)
        body = json.loads(self.requests[0].content)
        self.assertEqual(body["actions"], [action])
        self.assertTrue(body["idempotency_key"])
        self.s.receive(packet(1, "action_receipt", ok=True, summary="unrelated"))
        self.assertEqual(self.rows("select status from intents"), [("queued",)])

    def test_live_only(self):
        self.s.plan = [
            {
                "name": "one",
                "epoch": 0,
                "tick": 102,
                "clear": True,
                "assembly": "ship",
                "action": {"kind": "cancel_market_order", "order_id": "o"},
            }
        ]
        data = {
            "home_weather": {"clearance": "clear"},
            "assemblies": [{"assembly_id": "ship", "link_tier": "high_gain_pass"}],
        }
        self.s.receive(head(1, kind="hello"))
        self.s.receive(packet(1, **data))
        self.assertFalse(self.requests)
        self.pages.append({"ok": True, "queued": 1})
        self.s.receive(packet(2, **data))
        self.assertEqual(self.s.status()["intents"], {"one": "queued"})

    def test_replay_hold(self):
        self.s.plan = [
            {
                "name": "one",
                "epoch": 0,
                "tick": 101,
                "action": {"kind": "cancel_market_order", "order_id": "o"},
            }
        ]
        self.s.receive(head(1, kind="hello"))
        self.s.receive(packet(1, cash=42))
        self.assertEqual(self.s.status().get("cash"), 42)
        self.assertFalse(self.requests)

    def test_recovery_opt_in(self):
        self.s.recover = True
        self.pages.append({"tick": 102})
        self.s.receive(head(2, 2, kind="hello"))
        self.s.receive(head(2, 2, kind="hello"))
        self.assertEqual(
            self.rows("select path from snapshots"), [("/v1/company/state",)]
        )

    def test_main(self):
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "-m", "ground", "status", "--db", str(self.path)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["company"], "co-test")

    def test_finance(self):
        self.pages.append(
            {
                "tick": 10,
                "leaderboard": [
                    {
                        "rank": 1,
                        "score": {"company_id": "other", "net_economic_value": 10000},
                    },
                    {
                        "rank": 2,
                        "score": {
                            "company_id": "co-test",
                            "net_economic_value": 9000,
                            "cash": 8500,
                            "credit_debt": 0,
                            "dsn_downlink_cost": 1500,
                        },
                    },
                ],
            }
        )
        self.s.snapshot("/v1/leaderboard")
        self.assertEqual(self.s.status().get("finance", {}).get("behind_leader"), 1000)

    def test_compute_margin(self):
        self.assertTrue(hasattr(gs, "margin"))
        sector = {
            "base_price_usd": 165,
            "demand_capacity": 10,
            "tick_world_supply": 5.5,
        }
        self.assertAlmostEqual(
            gs.margin(sector, 4.5, 100, 50, 1000)["available_for_launch"], 39000
        )

    def test_receipt_report(self):
        self.s.receive(head(2, kind="hello"))
        self.s.receive(
            packet(
                1,
                "action_receipt",
                ok=True,
                command_id="cmd-1",
                queued_for_pass_tick=105,
                execute_tick=106,
            )
        )
        self.s.receive(packet(2, "action_receipt", ok=False))
        self.assertEqual(
            self.s.status().get("receipts"), [[1, "deferred"], [2, "failed"]]
        )

    def test_wrong_pass(self):
        self.s.plan = [
            {
                "name": "one",
                "epoch": 0,
                "tick": 101,
                "assembly": "ship",
                "action": {"kind": "cancel_market_order", "order_id": "o"},
            }
        ]
        self.s.receive(head(0, kind="hello"))
        self.s.receive(
            packet(
                1, assemblies=[{"assembly_id": "ship", "link_tier": "low_rate_beacon"}]
            )
        )
        self.assertFalse(self.requests)

    def test_payload_cost(self):
        catalog = {
            "modules": [
                {"kind": k, "import_cost": 100, "mass_t": 1}
                for k in (
                    "frame_orbital",
                    "solar_array",
                    "radiator",
                    "battery_bank",
                    "comms_relay",
                    "compute_cluster",
                )
            ],
            "earth_spaceports": [{"id": "earth_a", "manufacturing_cost_mult": 0.9}],
        }
        self.pages.extend(
            [
                catalog,
                {
                    "tick": 100,
                    "sectors": {
                        "orbital_compute": {
                            "base_price_usd": 165,
                            "demand_capacity": 10,
                            "tick_world_supply": 5.5,
                        }
                    },
                },
            ]
        )
        self.s.snapshot("/v1/catalog")
        self.s.snapshot("/v1/market/macro")
        self.s.receive(head(1, kind="hello"))
        self.s.receive(packet(1, home_spaceport_id="earth_a"))
        estimate = self.s.status().get("compute_estimate", {})
        self.assertEqual(estimate.get("module_cost"), 810)
        self.assertEqual(estimate["mass_t"], 9)
        self.assertEqual(estimate["gross_per_connected_tick"], 450)

    def test_rewind_disarms_old_plan(self):
        self.s.receive(head(1, kind="hello"))
        self.s.receive(packet(1))
        self.s.plan = [
            {
                "name": "one",
                "epoch": 0,
                "tick": 101,
                "action": {"kind": "cancel_market_order", "order_id": "o"},
            }
        ]
        self.pages.extend(
            [head(0, packets=[], has_more=False), {"ok": True, "queued": 1}]
        )
        self.s.receive(head(0, kind="hello"))
        self.s.receive(packet(1))
        self.assertFalse(self.s.status()["intents"])
