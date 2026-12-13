import unittest
from importlib.util import find_spec

if find_spec("ground.mining_screen"):
    from ground import mining_screen as screen
else:
    screen = None


class CommercialReview(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(screen, "missing mining screen")

    def test_export_includes_own_impact(self):
        market = {
            "base_price_usd": 105000,
            "tick_world_supply": 1,
            "demand_capacity": 0.65,
        }
        prices = screen.exports(
            market, {"pgms": 105000, "refined_rare": 58500, "thorium_isotopes": 92000}
        )
        self.assertAlmostEqual(prices["pgms"]["gross"], 42573.83635136, places=4)
        self.assertAlmostEqual(prices["pgms"]["limit"], 34059.069081, places=4)

    def test_catalog_spot_already_includes_existing_rare_metal_supply(self):
        # At half base price, another tonne integrates from 2 to 3.
        market = {
            "base_price_usd": 105000,
            "clearing_price_usd": 52500,
            "tick_world_supply": 1,
            "demand_capacity": 0.65,
        }
        result = screen.exports(
            market, {"pgms": 52500, "refined_rare": 29250, "thorium_isotopes": 46000}
        )
        self.assertAlmostEqual(result["pgms"]["gross"], 42573.83635136, places=4)
        self.assertAlmostEqual(
            result["thorium_isotopes"]["gross"], 37302.789946, places=4
        )
        self.assertAlmostEqual(result["refined_rare"]["limit"], 18975.76706, places=4)

    def test_prior_bids_are_separate_from_current_book(self):
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            b = {
                "company_id": "buyer",
                "side": "buy",
                "commodity": "water_ice",
                "limit_price": 10000,
                "expires_tick": 4100,
            }
            (p / "book-3464.json").write_text(
                json.dumps(
                    {
                        "tick": 3464,
                        "orders": [b, dict(b, limit_price=90000, side="sell")],
                    }
                )
            )
            self.assertEqual(
                screen.historical(p), {"water_ice": {"tick": 3464, "bid": 10000}}
            )

    def test_price_ranking_excludes_unverified_or_late_deliveries(self):
        costs = dict.fromkeys(
            (
                "extraction",
                "processing",
                "freight",
                "infrastructure",
                "maintenance",
                "fees",
                "losses",
                "holding",
                "purchase",
            ),
            10,
        )
        base = {
            "node": "moon",
            "commodity": "water_ice",
            "costs": costs,
            "qty": 2,
            "gross": 135,
            "eta": 3,
            "alternative": 0,
        }
        result = screen.rank(
            [
                base,
                dict(base, eta=9, gross=300),
                dict(base, gross=999, costs={}),
                dict(base, gross=150),
            ],
            9,
        )
        self.assertEqual([r["profit"] for r in result], [60, 45])
        self.assertEqual(result[0]["profit_per_tick"], 20)

    def test_survey_transfer_requires_matching_verified_survey(self):
        surveys = {"earth": 2}

        def proposal(node):
            return {
                "id": node,
                "terms": {"kind": "survey_data_transfer", "node_id": node},
                "payment": 20,
            }

        result = screen.licenses(surveys, [proposal("moon"), proposal("earth")])
        self.assertEqual(result["matched"], ["earth"])
        self.assertEqual(result["unverified"], ["moon"])

    def test_selling_fee_counts_as_expense_for_markup(self):
        from ground import mining

        b = {
            "company_id": "buyer",
            "node_id": "leo",
            "commodity": "metals",
            "remaining_qty": 1,
            "limit_price": 200,
            "expires_tick": 6000,
            "id": "b",
        }
        a = dict(b, company_id="seller", limit_price=100, id="a")
        route = mining.logistics({"bids": [b], "asks": [a], "fee": 0.005}, [])[0]
        self.assertAlmostEqual(route["extra_cost_room"], 58.5)

    def test_only_current_costed_stock_with_unexpired_bids_ranks(self):
        import sqlite3
        from contextlib import closing

        from ground import mining

        with closing(sqlite3.connect(":memory:")) as db:
            mining.initialize(db)
            b = {
                "id": "bid",
                "company_id": "buyer",
                "commodity": "metals",
                "node_id": "moon",
                "remaining_qty": 2,
                "limit_price": 200,
                "expires_tick": 5005,
            }
            market = {"fee": 0.005, "bids": [b], "asks": []}
            costs = dict.fromkeys(
                (
                    "extraction",
                    "processing",
                    "freight",
                    "infrastructure",
                    "maintenance",
                    "losses",
                    "holding",
                    "purchase",
                ),
                10,
            )
            mining.cost_lot(db, "bid", "moon", "metals", 2, 2, 5000, 5004, costs, 0)
            self.assertEqual(mining.opportunities(db, market, 5000), [])
            mining.record(db, "receipt", "production", 20, "metals", 2, "moon")
            result = mining.opportunities(db, market, 5000)
            self.assertEqual(result[0]["profit"], 318)
            self.assertEqual(mining.opportunities(db, market, 5003), [])
            self.assertEqual(mining.opportunities(db, market, 5004), [])
            self.assertEqual(mining.opportunities(db, market, 4999), [])
            b["remaining_qty"] = 1
            self.assertEqual(mining.opportunities(db, market, 5000), [])
            b["remaining_qty"] = 2
            mining.cost_lot(
                db, "bid", "moon", "metals", 2, 2, 5001, 5005, dict(costs, fees=20), 0
            )
            self.assertEqual(mining.opportunities(db, market, 5001)[0]["profit"], 298)

    def test_funded_lot_caps_use_depth_executions_and_both_fees(self):
        bid = {
            "company_id": "buyer",
            "commodity": "lox",
            "node_id": "leo_return",
            "remaining_qty": 3,
            "limit_price": 2000,
            "expires_tick": 5300,
            "id": "bid",
        }
        fills = [
            {
                "buyer_id": "buyer",
                "commodity": "lox",
                "node_id": "leo_return",
                "price": 1900,
                "quantity": 8,
                "tick": 5157,
            },
            {
                "buyer_id": "other",
                "commodity": "lox",
                "node_id": "leo_return",
                "price": 2500,
                "quantity": 5,
                "tick": 5160,
            },
        ]
        quote = screen.exit_screen(bid, fills, 0.005, 5200, 10080)
        self.assertEqual(quote["gross"], 6000)
        self.assertEqual(quote["room"], 4770)
        self.assertAlmostEqual(quote["ask_cap"], 1582.08955224)
        self.assertEqual(quote["last_fill"], 1900)
        self.assertEqual(quote["ticks"], 100)
        self.assertEqual(quote["at_last_fill"], 4531.5)

    def test_sourcing_compares_same_volume_and_excludes_buyers_own_stock(self):
        ask = {
            "commodity": "lox",
            "node_id": "remote",
            "remaining_qty": 1,
            "limit_price": 100,
            "company_id": "supplier",
            "expires_tick": 5900,
        }
        market = {
            "asks": [
                dict(ask, limit_price=200, remaining_qty=3),
                ask,
                dict(ask, node_id="local", limit_price=300, remaining_qty=2),
                dict(ask, company_id="customer", limit_price=5),
                dict(ask, commodity="metals", limit_price=1),
            ],
            "bids": [dict(ask, limit_price=85, node_id="local")],
            "fee": 0.005,
        }
        r = screen.sourcing(market, "lox", "local", 2, "customer")
        self.assertEqual(r["local"]["bid"], 85)
        self.assertEqual(r["local"]["buy_limit_total"], 603)
        alternative = r["other"]["remote"]
        self.assertEqual(alternative["available"], 4)
        self.assertEqual(alternative["buy_limit_total"], 402)
        self.assertEqual(alternative["freight_ceiling"], 201)
        self.assertEqual(alternative["freight_per_t"], 100.5)
        self.assertEqual(alternative["expires"], 5900)
        self.assertIsNone(
            screen.sourcing(market, "lox", "local", 3, "customer")["other"]["remote"][
                "freight_ceiling"
            ]
        )
        self.assertIsNone(
            screen.sourcing(market, "lox", "local", 5, "customer")["other"]["remote"][
                "buy_limit_total"
            ]
        )
        self.assertEqual(
            screen.sourcing(market, "water_ice", "local", 1, "customer")["local"][
                "available"
            ],
            0,
        )
        with self.assertRaises(ValueError):
            screen.sourcing(market, "lox", "local", 0, "customer")

    def test_freight_flags_hazards_no_capacity_and_expiry(self):
        route = {
            "destination": "b",
            "tonnes": 6.4,
            "other": {"a": {"freight_ceiling": 6432, "expires": 6100}},
            "local": {"expires": 6050},
        }
        nodes = [
            {"id": "a", "collision_risk_pct": 100},
            {"id": "b", "collision_risk_pct": 2},
        ]
        carrier = {
            "service_kind": "haulage",
            "node_id": "a",
            "destination_node": "b",
            "capacity": 6.4,
            "unit_price": 500,
            "company_id": "carrier",
        }
        freight = {
            "company": "co-36910",
            "epoch": 12,
            "tick": 5700,
            "status": "read-only",
            "metrics": {"available_t": 0},
        }
        risk = screen.transport_review(
            route,
            nodes,
            freight,
            [dict(carrier, capacity=6), dict(carrier, destination_node="a")],
            12,
        )
        self.assertEqual(risk["a"]["collision_pct"], [100, 2])
        self.assertEqual(risk["a"]["freight_t"], 0)
        self.assertEqual(risk["a"]["expiry"], 6050)
        self.assertIsNone(risk["a"]["advertised_cost"])
        self.assertIn("collision", risk["a"]["hold"])
        self.assertIn("capacity", risk["a"]["hold"])
        alt = screen.transport_review(
            route, nodes[1:], dict(freight, epoch=11), [carrier], 12
        )["a"]
        self.assertIsNone(alt["freight_t"])
        self.assertEqual(alt["advertised_cost"], 3200)
        self.assertEqual(alt["remaining_before_risk"], 3232)
        self.assertIn("unknown risk", alt["hold"])
