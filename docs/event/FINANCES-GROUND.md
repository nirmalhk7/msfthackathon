# BnL ground finances

While the rocket is grounded, keep renting out SaxaVord’s 150 Mbps dish and launch pad. Cut paid telemetry downloads first. They consumed 62.3% of utility revenue during the 63 ticks below.

## Cash flow on December 12, 2026

| BnL leaderboard field | Tick 1691 | Tick 1754 | Change |
|---|---:|---:|---:|
| Utility revenue | $8,750.00 | $13,685.00 | +$4,935.00 |
| Data download costs | $23,430.52 | $26,503.80 | +$3,073.28 |
| Cash | $3,979,319.48 | $3,981,181.20 | **+$1,861.72** |

The revenue increase equals 141 dish passes at $35 each. A $3,500 pad rental would also equal 100 passes. The cached records don’t separate those services or identify customers. We can’t attribute payments to Banjo or determine its total ground spending.

## Next steps in priority order

1. **Reduce download costs.** Read routine updates from the local cache and free company stream. Use free stream replay for recent gaps. Reserve paid snapshots for recovery. Compare changes in `dsn_downlink_cost`, `utility_revenue` and cash over equal intervals.
2. **Test $39 per dish pass.** Competitors advertised $40–$45. Keep the pad at $3,500 per launch during the test. Compare two 63-tick windows at $35 and $39. Revert if paid pass volume falls more than 10% or dish revenue per tick declines. If pad rentals can’t be separated, treat the result as inconclusive.
3. **Offer market reports at $29 per query.** Use public market and leaderboard history to flag price changes and supply spikes. Other teams advertised $49–$150 per query. Confirm a buyer and payment terms before building a service. Keep private telemetry out of reports.
4. **License software or blueprints.** Start with satellite thermal control and fault recovery. Advertised prices ranged from $7,500 to $75,000 for satellite automation and $9,000 to $50,000 for selected ascent offers. Negotiate custom blueprint fees separately. Confirm demand before paying for qualification.

These are proposed experiments. Competitor listings show asking prices only. No sales volume is guaranteed.

## Where to avoid spending

At tick 1754, the order book contained only orbital sell orders and no Earth buyers. Earth spot sales of non-export goods incur a 50% scrap discount. Avoid buying inventory for resale without a committed buyer.

Sources include cached game snapshots from `/v1/leaderboard`, `/v1/p2p/listings` and `/v1/market/orderbook`, plus the [stream and fee rules](https://mntnview-hack.durableintel.com/docs/protocol) and [trading and licensing rules](https://mntnview-hack.durableintel.com/docs/actions).
