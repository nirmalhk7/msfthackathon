import unittest


class Reprice(unittest.TestCase):
    def setUp(self):
        self.order = {
            "company_id": "co-36910",
            "id": "ord-61955",
            "side": "sell",
            "node_id": "geo_ring",
            "commodity": "metals",
            "quantity": 5,
            "remaining_qty": 5,
            "limit_price": 1499,
            "created_tick": 6782,
            "expires_tick": 7382,
        }

    def quote(self, tick=6882, mid=2170, **changes):
        from ground.reprice import replacement

        return replacement(self.order | changes, tick, mid, 50)

    def test_waits_then_steps_down_once(self):
        self.assertIsNone(self.quote(6881))
        self.assertEqual(
            self.quote(7000),
            {
                "kind": "post_market_order",
                "side": "sell",
                "node_id": "geo_ring",
                "commodity": "metals",
                "limit_price": 1425,
                "quantity": 5,
                "ttl_ticks": 600,
            },
        )

    def test_protects_half_mid_after_fee(self):
        self.assertEqual(self.quote(limit_price=1100)["limit_price"], 1091)
        self.assertIsNone(self.quote(limit_price=1091))

    def test_skip_changed_or_expired_lots(self):
        for change in [
            {"remaining_qty": 4},
            {"company_id": "other"},
            {"side": "buy"},
            {"expires_tick": 6882},
            {"mid": 0},
        ]:
            self.assertIsNone(self.quote(**change))

    def test_stop_before_match_end(self):
        self.assertEqual(self.quote(10000, expires_tick=10060)["ttl_ticks"], 77)
        self.assertIsNone(self.quote(10078, expires_tick=10080))
