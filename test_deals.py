import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import httpx

from ground import deals, station


class DealFeed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)

    def read(self):
        return deals.cached_deals(self.cache)

    def test_no_cache_is_unknown_and_does_not_create_database(self):
        data = self.read()
        self.assertIsNone(data["ticks"]["contracts"])
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_latest_valid_per_view_excludes_private_fields(self):
        with sqlite3.connect(self.cache / "ground.db") as db:
            db.execute("create table snapshots(path,raw)")
            db.executemany(
                "insert into snapshots values(?,?)",
                [
                    ("/v1/p2p/listings", '{"tick":1,"listings":[]}'),
                    ("/v1/rfps", '{"tick":3,"rfps":[{"id":"polar"}]}'),
                    (
                        "/v1/company/telemetry",
                        '{"tick":2,"p2p_contracts":[{"id":"c1"}],"messages":["private"]}',
                    ),
                ],
            )
        db.close()
        market = self.cache / "ground-market.demo"
        market.mkdir()
        (market / "listings.json").write_text(
            '{"tick":5,"listings":[{"id":"lst-1","unit_price":0.35}]}'
        )
        (market / "rfps.json").write_text('{"tick":6,"rfps":')
        data = self.read()
        self.assertEqual(data["ticks"], {"listings": 5, "rfps": 3, "contracts": 2})
        self.assertEqual(data["listings"], [{"id": "lst-1", "unit_price": 0.35}])
        self.assertEqual(data["contracts"], [{"id": "c1"}])
        self.assertEqual(data["rfps"], [{"id": "polar"}])
        self.assertNotIn("private", json.dumps(data))

    def test_empty_contract_snapshot_has_known_tick(self):
        (self.cache / "company-telemetry.json").write_text(
            '{"tick":7,"p2p_contracts":[]}'
        )
        data = self.read()
        self.assertEqual(data["contracts"], [])
        self.assertEqual(data["ticks"]["contracts"], 7)


class LiveClock(unittest.TestCase):
    def test_only_free_ticket_and_stream_supply_live_ticks(self):
        from contextlib import nullcontext
        from types import SimpleNamespace

        def respond(request):
            if (request.method, request.url.path) != ("POST", "/v1/company/ws-ticket"):
                self.fail("Unexpected game request")
            return httpx.Response(200, json={"ticket": "wst-test"})

        def dial(url, **kwargs):
            if not url.startswith(
                "wss://space-race.durableintel.com/ws/company/stream?ticket=wst-test&after_seq=0"
            ):
                self.fail("Unexpected socket")
            frames = iter(
                [
                    '{"kind":"hello","current_tick":50}',
                    '{"kind":"dm_received","tick":49,"data":{"text":"private"}}',
                    '{"kind":"telemetry_pulse","tick":51}',
                ]
            )
            return nullcontext(SimpleNamespace(recv=lambda timeout: next(frames)))

        with station.API("test", httpx.MockTransport(respond)).client as client:
            ticks = deals.live_ticks(client, dial)
            self.assertEqual(next(ticks), 50)
            self.assertEqual(next(ticks), 51)
            ticks.close()

    def test_dashboard_clock_clears_disconnected_tick(self):
        from types import SimpleNamespace

        server = SimpleNamespace(tick=None)

        def ticks():
            yield 70
            self.assertEqual(server.tick, 70)
            raise TimeoutError()

        deals.follow_clock(server, ticks())
        self.assertIsNone(server.tick)
