"""Conservative sale steps for BnL's existing orbital lots."""

import math

from .rareearths import limit_order
from .semiconductors import US


def replacement(order, tick, mid, fee_bps):
    """Quote only untouched lots. Half hub mid is a proxy, not an appraisal."""
    ttl = min(600, 10077 - tick)
    if (
        ttl <= 0
        or order["company_id"] != US
        or order["side"] != "sell"
        or order["remaining_qty"] != order["quantity"]
        or not order["quantity"] > 0
        or not order["created_tick"] + 100 <= tick < order["expires_tick"]
        or not 0 < mid < math.inf
        or not 0 <= fee_bps < 10000
    ):
        return None
    previous = order["limit_price"]
    floor = math.ceil(mid / 2 / (1 - fee_bps / 10000))
    price = max(floor, math.ceil(previous * 0.95))
    if price >= previous:
        return None
    action = limit_order("sell", order, order["quantity"])
    return dict(action, limit_price=price, ttl_ticks=ttl)
