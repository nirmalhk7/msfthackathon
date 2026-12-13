import unittest

from ground import fiber


def order(key, item, side, price, qty, node="leo_return", owner="external", end=50):
    return {
        "id": key,
        "commodity": item,
        "side": side,
        "limit_price": price,
        "remaining_qty": qty,
        "node_id": node,
        "company_id": owner,
        "expires_tick": end,
    }


class FiberTests(unittest.TestCase):
    def test_net_profit_multiple_includes_principal_and_sale_fee(self):
        # $101,000 net proceeds allow $1,000 cost for $100,000 profit
        # before adding the fee itself to the cost basis.
        self.assertEqual(fiber.ceiling(101000, 0), 1000)
        self.assertEqual(fiber.ceiling(101000, 0.005), 495)
        self.assertLess(fiber.ceiling(101000, 0.01), 0)

    def test_only_full_external_live_bids_cover_batch(self):
        result = fiber.market(
            [
                order("old", "zblan_fiber", "buy", 999999, 0.6, end=40),
                order("self", "zblan_fiber", "buy", 999999, 0.6, owner="co-36910"),
                order("ask", "zblan_fiber", "sell", 999999, 0.6),
                order("small", "zblan_fiber", "buy", 200000, 0.1),
                order("buyer", "zblan_fiber", "buy", 101000, 0.6),
            ],
            40,
            0.005,
        )
        self.assertEqual([b["id"] for b in result["bids"]], ["small", "buyer"])
        self.assertEqual(result["bids"][1]["other_cost_limit"], 297)
        self.assertEqual(result["bids"][0]["covered_t"], 0.1)

    def test_inputs_cannot_be_combined_across_nodes(self):
        result = fiber.market(
            [
                order("rare", "refined_rare", "sell", 100, 0.45),
                order("si", "silicon", "sell", 100, 0.7, "leo_freeflyer"),
            ],
            40,
            0.005,
        )
        self.assertEqual(result["sources"]["leo_return"]["missing"], {"silicon": 0.7})
        self.assertIsNone(result["sources"]["leo_freeflyer"]["materials"])

    def test_cheapest_fill_includes_both_inputs_and_fees(self):
        result = fiber.market(
            [
                order("rare", "refined_rare", "sell", 100, 0.45),
                order("si", "silicon", "sell", 100, 0.7),
                order("lower", "silicon", "sell", 50, 0.1),
            ],
            40,
            0.005,
        )
        self.assertEqual(result["sources"]["leo_return"]["materials"], 110.55)

    def test_earth_sale_accounts_for_saturation_and_volume(self):
        sale = fiber.earth(175000, 0, 147.89337301587304)
        self.assertAlmostEqual(sale["gross"], 104862, delta=1)
        self.assertAlmostEqual(sale["all_cost_limit"], 1038.24, delta=0.02)
        self.assertLess(fiber.earth(175000, 200, 147.89337301587304)["gross"], 60000)

    def test_return_quote_without_product_name_surfaces_once(self):
        quote = {
            "id": "msg-45442",
            "topic": "Reentry haulage quote",
            "body": "Pickup node leo_return, up to 7 t per flight.",
            "sender_id": "co-36918",
            "recipient_id": "co-36910",
            "tick": 5415,
        }
        sent = dict(quote, sender_id="co-36910", recipient_id="co-36918")
        other = dict(quote, id="unrelated", topic="Other", body="Selling satellites")
        self.assertEqual(fiber.leads([sent, quote, quote, other]), [quote])
