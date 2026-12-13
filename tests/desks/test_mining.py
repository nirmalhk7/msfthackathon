import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ground import mining


class Mining(unittest.TestCase):
    def test_rig_sale_needs_verified_registration_and_funded_external_terms(self):
        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            offer = {
                "company_id": mining.US,
                "unit_price": 99,
                "capacity": 1,
                "service_kind": "software_license",
                "description": "BnL-Mine11 solar rig. Propose blueprint_license bp-61533 for $99.",
            }
            buyer = {
                "counterparty_id": mining.US,
                "proposer_id": "co-123",
                "id": "p2p-1",
                "status": "proposed",
                "payment": 99,
                "deadline_tick": 7100,
                "terms": {"kind": "blueprint_license", "blueprint_id": "bp-61533"},
            }
            self.assertEqual(mining.rig_offers(db, [offer], [buyer], 6800), {})
            receipt = {
                "ok": True,
                "created_id": "bp-61533",
                "summary": "registered blueprint 'BnL-Mine11' (bp-61533)",
            }
            db.execute(
                "insert into evidence values(1,6762,'action_receipt',?)",
                (json.dumps(receipt),),
            )
            for bad in (
                {"payment": 98},
                {"payment": 60001},
                {"proposer_id": mining.US},
                {"deadline_tick": 6801},
                {"terms": dict(buyer["terms"], extra=True)},
            ):
                self.assertEqual(
                    mining.rig_offers(db, [offer], [buyer | bad], 6800)["bp-61533"][
                        "eligible"
                    ],
                    [],
                )
            self.assertEqual(
                mining.rig_offers(db, [offer], [buyer], 6800)["bp-61533"]["eligible"],
                ["p2p-1"],
            )
            self.assertEqual(mining.accounts(db)["revenue"], 0)

    def test_quote_tracking_requires_echo_and_separates_other_desks(self):
        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            offer = {
                "kind": "send_comms",
                "recipient_id": "external",
                "topic": "Parts",
                "body": "12 t?",
            }
            db.execute(
                "insert into outreach values(1,'one','queued',?)",
                (json.dumps({"actions": [offer]}),),
            )
            self.assertEqual(mining.quote_threads(db), [])
            for seq, message in enumerate(
                [
                    dict(offer, sender_id=mining.US, body="Different desk"),
                    dict(offer, sender_id=mining.US),
                    {
                        "sender_id": "external",
                        "recipient_id": mining.US,
                        "body": "Need timing",
                    },
                    dict(offer, sender_id=mining.US, topic="Freight", body="15 t?"),
                    {
                        "sender_id": "external",
                        "recipient_id": None,
                        "body": "Public ad",
                    },
                ],
                2,
            ):
                db.execute(
                    "insert into evidence values(?,?,'dm_received',?)",
                    (seq, seq, json.dumps(message)),
                )
            self.assertEqual(
                mining.quote_threads(db),
                [
                    {
                        "party": "external",
                        "topic": "Parts",
                        "sent": 3,
                        "reply": 4,
                        "shared": 5,
                    }
                ],
            )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "desk"

    def test_private_floor_all_costs_and_strict_payback(self):
        costs = {
            "extraction": 10,
            "processing": 10,
            "freight": 10,
            "infrastructure": 20,
            "maintenance": 10,
            "fees": 10,
            "losses": 10,
            "holding": 10,
            "purchase": 10,
        }
        q = mining.negotiate(costs, 125, 2, 4, 5, 0)
        self.assertTrue(q["eligible"])
        self.assertEqual(
            (
                q["floor"],
                q["target"],
                q["profit_per_t"],
                q["max_purchase"],
                q["profit_per_tick"],
                q["roi"],
            ),
            (125, 140, 12.5, 10, 6.25, 0.25),
        )
        for gross, eta, alternative in [(124.99, 4, 0), (140, 5, 0), (140, 4, 41)]:
            self.assertFalse(
                mining.negotiate(costs, gross, 2, eta, 5, alternative)["eligible"]
            )
        for bad in [None, -1, float("nan")]:
            self.assertFalse(
                mining.negotiate(dict(costs, losses=bad), 150, 2, 4, 5, 0)["eligible"]
            )

    def test_receipts_separate_shared_cash_and_block_replay(self):
        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            mining.record(db, "a", "production", 0, "ice", 2, "moon")
            mining.record(db, "b", "capex", 40)
            mining.record(db, "c", "expense", 10)
            mining.record(db, "d", "savings", 8)
            for _ in range(2):
                mining.record(db, "e", "sale", 100, "ice", 1, "moon", "buyer")
            for party in ("co-36910", "co-40217", None):
                with self.assertRaises(ValueError):
                    mining.record(db, "f", "sale", 100, "ice", 1, "moon", party)
            with self.assertRaises(ValueError):
                mining.record(db, "e", "sale", 101, "ice", 1, "moon", "buyer")
            with self.assertRaises(ValueError):
                mining.record(db, "g", "sale", 50, "ice", 1, "earth", "buyer")
            a = mining.accounts(db)
            self.assertEqual(
                [
                    a[k]
                    for k in (
                        "revenue",
                        "profit",
                        "savings",
                        "capex",
                        "roi",
                        "inventory",
                    )
                ],
                [100, 50, 8, 40, 1, {"moon": {"ice": 1}}],
            )

    def test_only_external_funded_nonexpired_and_no_free_freight(self):
        b = {
            "id": "bid",
            "side": "buy",
            "company_id": "buyer",
            "node_id": "moon",
            "commodity": "metals",
            "remaining_qty": 2,
            "limit_price": 200,
            "escrowed_cash": 400,
            "expires_tick": 4610,
        }
        a = dict(b, id="ask", side="sell", company_id="seller", limit_price=100)
        book = {
            "orders": [
                b,
                a,
                dict(b, company_id="co-36910"),
                dict(b, escrowed_cash=399),
                dict(b, expires_tick=4600),
            ],
            "clearing_fee_bps": 50,
        }
        r = mining.trade(book, 4600)
        self.assertEqual(r["bids"], [b])
        self.assertEqual(mining.logistics(r, [])[0]["spread_before_risk"], 197)
        a["node_id"] = "earth"
        self.assertFalse(mining.logistics(r, []))
        l = {
            "service_kind": "haulage",
            "company_id": "carrier",
            "node_id": "earth",
            "destination_node": "moon",
            "capacity": 1,
            "unit_price": 10,
        }
        self.assertEqual(mining.logistics(r, [l])[0]["spread_before_risk"], 88.5)

    def test_survey_history_survives_restart_without_inventing_assets(self):
        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            p = {
                "seq": 8,
                "tick": 4591,
                "kind": "assay_discovery",
                "data": {
                    "node_id": "moon",
                    "survey_level": 2,
                    "revealed_deposits": {"metals": 3},
                    "direct_survey": True,
                    "discovered_quirk": None,
                },
            }
            nodes = [
                {
                    "id": "moon",
                    "kind": "surface",
                    "body_id": "moon",
                    "solar_flux": 0,
                    "lighting_mode": "standard_lunar",
                    "collision_risk_pct": 0,
                }
            ]
            mining.explore(db, [p, p], nodes)
            r = mining.explore(db, [], nodes)
            self.assertEqual(r["deposits"], {"moon": {"metals": 3}})
            self.assertEqual(r["surveys"], 1)
            self.assertFalse(mining.accounts(db)["inventory"])

    def test_stops_are_durable_and_pause_is_reversible(self):
        h = {
            "tick": 4600,
            "world_id": "cislunar_nea",
            "default_match_ticks": 10080,
            "status": "ok",
            "paused": False,
        }
        e = {
            "title": "SPACE RACE",
            "date": "December 12, 2026",
            "default_match_ticks": 10080,
        }
        me = {
            "company_id": "co-36910",
            "name": "BnL Corp.",
            "tick": 4600,
            "stream_latest_seq": 5400,
            "home_spaceport_id": "earth_saxavord",
        }
        hello = {
            "kind": "hello",
            "company_id": "co-36910",
            "stream_epoch": 13,
            "latest_seq": 5400,
            "current_tick": 4600,
        }
        self.assertEqual(
            mining.guard(h, e, me, hello, 4599, 5300, 49999999), "read-only"
        )
        self.assertEqual(
            mining.guard(dict(h, paused=True), e, me, hello, 4599, 5300, 0), "paused"
        )
        for obj, key, bad in [
            (h, "tick", 10080),
            (h, "tick", 4598),
            (h, "world_id", "other"),
            (me, "company_id", "other"),
            (hello, "stream_epoch", 10),
            (hello, "stream_epoch", 11),
            (hello, "stream_epoch", 12),
            (hello, "stream_epoch", 14),
            (hello, "latest_seq", 5300),
            (e, "title", "new"),
        ]:
            old = obj[key]
            obj[key] = bad
            self.assertEqual(mining.guard(h, e, me, hello, 4599, 5300, 0), "stop")
            obj[key] = old
        self.assertEqual(mining.guard(h, e, me, hello, 4599, 5300, 50000000), "stop")
        self.assertEqual(mining.run(self.root, None, stop=True)["status"], "stop")
        self.assertEqual(mining.run(self.root, None)["status"], "stop")

    def test_overlap_and_atomic_recovery(self):
        with mining.lock(self.root):
            self.assertEqual(mining.run(self.root, None)["status"], "busy")

        class Offline:
            def get(self, path):
                raise TimeoutError

        with self.assertRaises(TimeoutError):
            mining.run(self.root, Offline())
        self.assertEqual(mining.run(self.root, None, stop=True)["status"], "stop")
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)

    def test_processing_compares_byproducts_to_direct_exit(self):
        recipe = {
            "id": "refine",
            "inputs": {"rare_earths": 1.6},
            "outputs": {"refined_rare": 0.48, "metals": 0.3},
        }
        bid = {
            "node_id": "leo",
            "commodity": "refined_rare",
            "remaining_qty": 0.45,
            "limit_price": 40000,
        }
        raw = dict(bid, commodity="rare_earths", remaining_qty=2, limit_price=12000)
        r = mining.process([recipe], {"bids": [bid, raw], "asks": [], "fee": 0.005})[0]
        self.assertEqual(
            (r["net_output_bids"], r["raw_exit"], r["unsold"]["metals"]),
            (17910, 19104, 0.3),
        )
        self.assertIsNone(r["input_cost"])

    def test_site_controller_shutdown_and_power_limited_output(self):
        mods = [
            {
                "kind": k,
                "import_cost": 100,
                "mass_t": 1,
                "power_draw_kw": 20 if k == "extractor" else 0,
                "power_gen_kw": 100 if k == "solar_array" else 0,
                "heat_gen_kw": 1,
                "heat_reject_kw": 30 if k == "radiator" else 0,
                "extraction_rate_t": 2 if k == "extractor" else 0,
                "slot_capacity": 12,
            }
            for k in (
                "frame_static",
                "extractor",
                "solar_array",
                "battery_bank",
                "radiator",
                "sensor_suite",
                "mass_driver",
            )
        ]
        r = mining.engineer(
            mods,
            1,
            [{"id": "moon", "solar_flux": 0.1}, {"id": "crater", "solar_flux": 0}],
        )
        self.assertEqual(r["nominal_t_per_tick"], {"moon": 1, "crater": 0})
        self.assertTrue(r["safe_shutdown"])
        self.assertEqual(r["hardware"], 600)

    def test_free_replay_atomic_read_only_report_and_stream_loss(self):
        class Feed:
            def hello(self):
                return {
                    "company_id": "co-36910",
                    "kind": "hello",
                    "stream_epoch": 13,
                    "current_tick": 4600,
                    "latest_seq": 10,
                }

            def get(self, path):
                if path == "/v1/health":
                    return {
                        "world_id": "cislunar_nea",
                        "tick": 4600,
                        "default_match_ticks": 10080,
                        "paused": False,
                        "status": "ok",
                        "tick_ms": 2500,
                    }
                if path == "/v1/event":
                    return {
                        "date": "December 12, 2026",
                        "title": "SPACE RACE",
                        "default_match_ticks": 10080,
                    }
                if path == "/v1/company/whoami":
                    return {
                        "company_id": "co-36910",
                        "name": "BnL Corp.",
                        "home_spaceport_id": "earth_saxavord",
                        "tick": 4600,
                        "stream_latest_seq": 10,
                        "cash_usd": 8000,
                        "net_economic_value": 60000000,
                    }
                if path == "/v1/company/stream?after_seq=0&limit=1000":
                    return {
                        "company_id": "co-36910",
                        "latest_seq": 10,
                        "current_tick": 4600,
                        "has_more": False,
                        "packets": [
                            {
                                "kind": "dm_received",
                                "seq": 10,
                                "tick": 4600,
                                "data": {
                                    "sender_id": "buyer",
                                    "body": "ice",
                                    "topic": "survey",
                                },
                            }
                        ],
                    }
                if path == "/v1/catalog":
                    raise TimeoutError
                raise AssertionError(path)

        with self.assertRaises(TimeoutError):
            mining.run(self.root, Feed())
        with closing(sqlite3.connect(self.root / "ledger.sqlite")) as db:
            self.assertEqual(db.execute("select count(*) from cycles").fetchone()[0], 0)
            self.assertEqual(
                db.execute("select count(*) from evidence").fetchone()[0], 0
            )

    def test_quotes_discount_after_silence_and_hold_on_interest(self):
        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            r = {
                "status": "read-only",
                "company": "co-36910",
                "epoch": 13,
                "tick": 5550,
                "profit": 0,
                "revenue": 0,
                "messages": [],
                "proposals": [],
                "listings": [
                    {
                        "id": "lst-43677",
                        "company_id": "co-37003",
                        "service_kind": "survey_intel",
                    }
                ],
            }
            q = mining.offers(db, r, 0)
            self.assertEqual(
                [(x["recipient_id"], x["kind"]) for x in q],
                [("co-37003", "send_comms"), (None, "send_comms")],
            )
            self.assertIn("$20", q[1]["body"])
            self.assertFalse(mining.offers(db, r, None))
            self.assertFalse(mining.offers(db, r, 1))
            for bad in [
                {"status": "stop"},
                {"epoch": 12},
                {"epoch": 14},
                {"tick": 10080},
                {"company": "other"},
                {"profit": 50000000},
            ]:
                self.assertFalse(mining.offers(db, r | bad, 0))
            sent = []

            def queue(path, payload):
                sent.append((path, payload))
                return {"ok": True, "company_id": "co-36910", "queued": 2}

            mining.publish(db, r, 0, queue)
            self.assertEqual(sent[0][0], "/v1/company/actions")
            self.assertEqual(sent[0][1]["actions"], q)
            self.assertFalse(mining.offers(db, r | {"tick": 5598}, 0))
            r["tick"] = 5646
            self.assertFalse(
                mining.offers(db, r | {"proposals": [{"id": "incoming"}]}, 0)
            )
            self.assertFalse(mining.offers(db, r | {"revenue": 20}, 0))
            cheaper = mining.offers(db, r, 0)
            self.assertEqual(len(cheaper), 1)
            self.assertIn("$15", cheaper[0]["body"])
            self.assertIsNone(cheaper[0]["recipient_id"])
            mining.publish(
                db, r, 0, lambda *_: {"ok": True, "company_id": "co-36910", "queued": 1}
            )
            r["tick"] += 96
            final = mining.offers(db, r, 0)
            self.assertEqual(len(final), 2)
            self.assertIn("$250", final[0]["body"])
            self.assertIn("$10", final[1]["body"])
            self.assertEqual(len(mining.offers(db, r | {"listings": []}, 0)), 1)
            reply = {
                "sender_id": "co-37003",
                "recipient_id": "co-36910",
                "body": "No thanks",
            }
            public = mining.offers(db, r | {"messages": [reply]}, 0)
            self.assertEqual([x["recipient_id"] for x in public], [None])
            r["messages"] = [
                {
                    "sender_id": "buyer",
                    "recipient_id": "co-36910",
                    "topic": "Mining",
                    "body": "quote for price report",
                }
            ]
            self.assertFalse(mining.offers(db, r, 0))

    def test_uncertain_send_never_retried(self):
        path = self.root.with_suffix(".sqlite")
        r = {
            "status": "read-only",
            "company": "co-36910",
            "epoch": 13,
            "tick": 5550,
            "profit": 0,
            "revenue": 0,
            "messages": [],
            "proposals": [],
            "listings": [],
        }

        def timeout(path, payload):
            raise TimeoutError

        with closing(sqlite3.connect(path)) as db:
            mining.initialize(db)
            with self.assertRaises(TimeoutError):
                mining.publish(db, r, 0, timeout)
        with closing(sqlite3.connect(path)) as db:
            self.assertFalse(mining.offers(db, r | {"tick": 5750}, 0))

    def test_discount_targets_only_verified_leads_once(self):
        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            r = {
                "status": "read-only",
                "company": "co-36910",
                "epoch": 13,
                "tick": 5657,
                "profit": 0,
                "revenue": 0,
                "messages": [],
                "proposals": [],
                "listings": [],
                "market": {"asks": []},
            }
            db.execute(
                "insert into outreach values(5561,'first','queued',?)",
                (
                    '{"actions":[{"topic":"BnL Mining price report","recipient_id":null}]}',
                ),
            )
            self.assertEqual(
                [m["recipient_id"] for m in mining.offers(db, r, 0)], [None]
            )
            r["listings"] = [
                {
                    "id": "lst-43169",
                    "service_kind": "refining",
                    "company_id": "co-42476",
                    "description": "We also BUY refined_rare and water_ice",
                }
            ]
            r["market"]["asks"] = [
                {
                    "node_id": node,
                    "commodity": "lox",
                    "remaining_qty": 5,
                    "company_id": "supplier",
                    "limit_price": price,
                }
                for node, price in [("leo_freeflyer", 1600), ("leo_return", 2600)]
            ]
            bids = mining.offers(db, r, 0)
            self.assertCountEqual(
                [m["recipient_id"] for m in bids], [None, "co-42476", "co-38318"]
            )
            for m in bids:
                self.assertEqual(m["kind"], "send_comms")
                self.assertIn("$15", m["body"])
            mining.publish(
                db, r, 0, lambda *_: {"ok": True, "company_id": "co-36910", "queued": 3}
            )
            r["tick"] += 96
            self.assertEqual(
                [m["recipient_id"] for m in mining.offers(db, r, 0)], [None]
            )

    def test_repeat_customer_quote_requires_two_clearings_and_real_depth(self):
        import json

        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            for t in (5561, 5657, 5758):
                db.execute(
                    "insert into outreach values(?,?,?,?)",
                    (
                        t,
                        str(t),
                        "queued",
                        json.dumps(
                            {
                                "actions": [
                                    {
                                        "recipient_id": None,
                                        "topic": "BnL Mining price report",
                                    }
                                ]
                            }
                        ),
                    ),
                )
            fill = {
                "tick": 5788,
                "commodity": "metals",
                "buyer_id": "co-36918",
                "seller_id": "co-36967",
                "node_id": "leo_return",
                "quantity": 25,
                "price": 597.5,
                "id": "one",
            }
            other = dict(fill, id="two", quantity=3.5)
            ask = {
                "company_id": "co-36967",
                "node_id": "leo_return",
                "commodity": "metals",
                "remaining_qty": 28.5,
                "limit_price": 595,
                "expires_tick": 6100,
            }
            r = {
                "status": "read-only",
                "company": "co-36910",
                "epoch": 13,
                "tick": 5854,
                "profit": 0,
                "revenue": 0,
                "messages": [],
                "proposals": [],
                "listings": [],
                "market": {"asks": [ask], "bids": [], "fee": 0.005},
            }

            def history(t, fills):
                db.execute(
                    "insert into history values(?,?,?)",
                    ("market/orderbook", t, json.dumps({"recent_trades": fills})),
                )

            history(5792, [fill, other])
            history(5800, [fill, other])
            self.assertFalse(mining.offers(db, r, 0))
            history(5780, [dict(fill, id="three", tick=5778)])
            ask["remaining_qty"] = 28
            self.assertFalse(mining.offers(db, r, 0))
            ask["remaining_qty"] = 28.5
            ask["limit_price"] = 597.4
            self.assertFalse(mining.offers(db, r, 0))
            ask["limit_price"] = 595
            self.assertFalse(mining.offers(db, r | {"tick": 6000}, 0))
            inquiry = {
                "actions": [
                    {
                        "kind": "send_comms",
                        "topic": "BnL Mining seeks rare-earth surveys, delivery and buyers",
                        "recipient_id": None,
                    }
                ]
            }
            db.execute(
                "insert into outreach values(5808,'assay','queued',?)",
                (json.dumps(inquiry),),
            )
            q = mining.offers(db, r, 0)
            self.assertEqual([x["recipient_id"] for x in q], ["co-36918"])
            self.assertIn("28.5 t", q[0]["body"])
            self.assertIn("$10", q[0]["body"])
            self.assertEqual(q[0]["kind"], "send_comms")
            listing = {
                "company_id": mining.US,
                "service_kind": "survey_intel",
                "description": "BnL Mining $2 price check by DM.",
                "unit_price": 2,
                "capacity": 1,
            }
            r["shared_listings"] = [
                dict(listing, company_id="co-999"),
                dict(listing, description="BnL Mining export analysis"),
            ]
            self.assertIn("$10", mining.offers(db, r, 0)[0]["body"])
            r["shared_listings"].append(listing)
            self.assertIn("$2 ", mining.offers(db, r, 0)[0]["body"])
            ask["limit_price"] = 597.4
            self.assertIn("$2 ", mining.offers(db, r, 0)[0]["body"])
            ask["limit_price"] = 597.45
            self.assertFalse(mining.offers(db, r, 0))
            ask["limit_price"] = 595
            mining.publish(
                db, r, 0, lambda *_: {"company_id": "co-36910", "ok": True, "queued": 1}
            )
            history(5949, [dict(fill, id="four", tick=5948)])
            self.assertFalse(mining.offers(db, r | {"tick": 5950}, 0))

    def test_declined_report_is_not_demand_and_suppresses_future_contacts(self):
        import json

        refusal = {
            "sender_id": "co-36982",
            "recipient_id": "co-36910",
            "topic": "price report",
            "body": "We are not buying a price report now.",
        }
        r = {"messages": [refusal], "proposals": [], "revenue": 0}
        self.assertFalse(mining.interest(r))
        self.assertTrue(
            mining.interest(
                dict(
                    r,
                    messages=[dict(refusal, body="What does the price report cover?")],
                )
            )
        )
        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            db.execute(
                "insert into evidence values(1,5800,'dm_received',?)",
                (json.dumps(refusal),),
            )
            fills = [
                {
                    "commodity": "metals",
                    "buyer_id": "co-36982",
                    "seller_id": "co-36967",
                    "node_id": "leo_return",
                    "quantity": 10,
                    "price": 610,
                    "id": str(t),
                    "tick": t,
                }
                for t in [5795, 5799]
            ]
            db.execute(
                "insert into history values('market/orderbook',5800,?)",
                (json.dumps({"recent_trades": fills}),),
            )
            ask = {
                "company_id": "co-36967",
                "node_id": "leo_return",
                "commodity": "metals",
                "remaining_qty": 20,
                "limit_price": 590,
                "expires_tick": 6100,
            }
            self.assertFalse(
                mining.repeat_buyers(
                    db, {"bids": [], "asks": [ask], "fee": 0.005}, 5801
                )
            )
