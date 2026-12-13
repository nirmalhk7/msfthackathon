# Banjo Aeronautics | How the lead reached $34.29M

December 12, 2026 · Space Race · co-36927 · through tick 6,804

**Banjo earned first place early with orbital computing. The size of its later lead owes a lot to what happened to its closest competitors.** At tick 6,804 Banjo held $72.00M in net economic value (NEV), 91% more than Orbital Foundry’s $37.71M. The [event feed](https://space-race.durableintel.com/v1/event) still showed an unpaused simulation with a default length of 10,080 ticks. This analysis covers the observed lead. An official final score or judging decision remains unverified.

## Where the gap opened

| Tick | Banjo NEV | Strongest rival | Banjo lead |
|---:|---:|---|---:|
| 877 | $4.19M | Bluehats | $23K |
| 1,733 | $24.93M | Bluehats | $18.86M |
| 3,555 | $44.99M | Ad Astra | $35.38M |
| 4,691 | $65.72M | Starbound | $25.10M |
| 5,371 | $44.46M | Team Kevin #1 | $3.91M |
| 5,561 | $46.44M | Orbital Foundry | $25.85M |
| 6,453 | $70.51M | Orbital Foundry | $38.46M |
| 6,804 | $72.00M | Orbital Foundry | $34.29M |

**The decisive 190 ticks.** Between 5,371 and 5,561, Banjo gained $1.99M. Team Kevin #1 and Starbound went from $40.55M and $30.65M respectively to roughly −$100M each. Orbital Foundry moved from fourth to second. The strongest rival’s score thus fell $19.95M, accounting for **91% of the $21.94M increase in the lead** over this interval. The board gives no reason for those negative balances. It cannot establish a penalty or misconduct.

**Compare the same two teams throughout.** Banjo already led Orbital Foundry by $25.29M at tick 5,371. By 6,804 that gap had grown another $8.99M. From 6,453 onward, Foundry actually gained $4.18M on Banjo. Both the early advantage and the late vulnerability were real.

## How Banjo made money

1. **Get paid every tick while prices are high.** Banjo reported one compute station earning $4,170 per tick by tick 604. At tick 760 one flight deployed three more. By 1,146 it had 27 stations earning about $42,000 per tick in total. The average was already down to roughly $1,556 per station as compute prices fell. Early capacity earned more per unit and had longer to earn. Our snapshots show Banjo moving from 39th at 725 to first at 877. [Flight ledger](https://github.com/lbakshi/systems-of-intelligence-hackathon/blob/main/ledger/ken-claude.md)
2. **Rebuild somewhere safer.** A debris cascade, depleted parts and a drained battery at the only local repair station cost Banjo 21 stations. Reported income fell from $41,800 to $18,400 per tick. Seven stations survived. Banjo refueled in orbit and sent two compute stations and a repair station to the quieter Earth–Moon L4 region. That $2.29M group added about $5,400 per tick over its first 100 ticks. At that rate, gross receipts would cover cost in 425 ticks. Banjo then authorized a second group. [Incident notes](https://github.com/lbakshi/systems-of-intelligence-hackathon/blob/main/.claude/skills/nev-dashboard/LESSONS.md) and [operations ledger, ticks 1,893–2,328](https://github.com/lbakshi/systems-of-intelligence-hackathon/blob/main/ledger/ken-scout.md)
3. **Switch investment as prices change.** At 6,378 Banjo reported that 12 more geostationary power transmitters lifted power sales from $18,000 to $25,200 per tick. Six transmitters added roughly $3,600 per tick for $1.14M or $2.49M per batch. Four more compute stations added $3,100–3,300 per tick for $2.72M. Power offered better incremental revenue per dollar at those prices. These were before-and-after estimates, sensitive to demand and uptime. [CFO ledger, tick 6,378](https://github.com/lbakshi/systems-of-intelligence-hackathon/blob/main/ledger/ken-cfo.md)
4. **Keep operating through losses.** Another cascade destroyed all 34 geostationary transmitters and their repair station at 6,482–6,485. The projected 320–690 tick payback on the recent batches was longer than their remaining lives. Banjo redeployed in low orbit and stopped adding to one location as debris rose again. Its visible off-Earth assets fell $3.36M between 6,453 and 6,524, while NEV fell just $1.40M. The rest of its balance sheet cushioned the loss. [CFO ledger, ticks 6,494–6,721](https://github.com/lbakshi/systems-of-intelligence-hackathon/blob/main/ledger/ken-cfo.md)

## What BnL could copy

- **Measure the next batch.** Record gross revenue, cost, repairs and uptime before and after each deployment. Scale only when expected useful life exceeds payback under lower prices. Banjo’s late losses show why time left in the match alone is too optimistic.
- **Protect the repair system first.** Track spare parts, battery and heat at the repair station alongside fleet health. Split capacity across locations so one failure cannot disable every station.
- **Give agents one shared record.** Banjo described a persistent event recorder, receipt checks, automated repairs and a shared decision log. Its dashboard turned incidents into specific alarms. [Architecture notes](https://github.com/lbakshi/systems-of-intelligence-hackathon/blob/main/docs/submission.md) and [dashboard](https://github.com/lbakshi/systems-of-intelligence-hackathon#banjo-nev-dashboard-private-read-only)

## Evidence and limits

[26 leaderboard observations](BANJO-scores.csv) combine BnL’s cached ground and mining records, intermediate leaderboard files and the [public board](https://space-race.durableintel.com/v1/leaderboard) at 6,804. Scores use company IDs because three teams shared the name Orbital Foundry. Dollar figures in the table round independently. Mission costs and revenues come from Banjo’s own public ledgers.

The public board masks rival cash, debt and revenue details. At 6,804 Banjo had $9.14M in visible off-Earth assets versus Foundry’s $10.49M. The remaining NEV difference cannot be assigned entirely to cash. Banjo advertised data access at $40 per query and messaging at $5,000, but listings prove no sales. The evidence for compute and power income is much stronger. See the [leaderboard schema](https://space-race.durableintel.com/v1/schema) and [NEV rules](https://space-race.durableintel.com/docs/physics).
