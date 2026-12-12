# Strategy loop and what our logs say (Dec 12, ~13:45, tick ~3930)

Inputs: `BnL Corp. revenue options and what we need` (snapshot at tick ~3200), commit 1f4187e,
`docs/INCIDENT-first-orbit.md`, `docs/INCIDENT-second-orbit.md`, `docs/PLAYBOOK.md`, the recorder
database, and a fresh free `/v1/catalog`.

## The revenue memo is out of date
| Memo assumption (tick ~3200) | Now (tick ~3930) |
|---|---|
| Beamed energy $343/MWh, ~$770/tick per satellite | **$219/MWh**, falling; world supply +0.35 MWh every tick |
| Beamed satellite pays back in ~300 ticks: "do first" | At our measured yield it pays back only at an orbit with almost no debris |
| Compute 4.2x oversupplied | **7.1x**, $110 |
| NEV $3.89M | $3.50M, rank 47 of 78 (m1 cost ~$395k) |

## Mistakes in our logs, and the rule that now prevents each
| Mistake | Cost | Rule (where) |
|---|---|---|
| Deployed into 166 t of debris at `sso_polar`; 3% health per tick whatever we did | ~$395k (m1) | No deploy above 20 t; EV is computed from the node's live debris (`agents/strategist.py`) |
| Caretaker browned out the spent stage (auto_repair 15 kW on 4.5 kW of solar) | stage shattered, +30 t debris next to our satellite | Lesson `brownout` |
| `deploy_kit` sent the tick the rocket arrived, then gave up | 16 ticks unprotected | Lesson `deploy_timing` |
| Server changed v18.4 -> v18.3 and dropped a sensor | $2,000 test run | `policy.check_version` (existing) |
| Polling `/company/state` and `/telemetry` | $33.2k in fees | Fixed: flat since tick 1962 |
| Counted on insurance | $0 paid for either in-orbit loss | Lesson `insurance`; insurance is not in the EV |
| The flight check assumed `sso_polar` at -15.7 deg | would have hidden the plane-change fuel | `policy.check_flight_program(az=, dest=)` now counts the server's plane-change burn |

## High-leverage points
1. **Debris decides everything.** A satellite pays back only where debris stays below about
   0.2-1.7 t (the break-even the loop prints per node). `sso_polar` 135 t, `leo_return` went
   0 -> 10.5 t in about 10 minutes, `leo_freeflyer` 0 t. Read it every pass; never launch on an old reading.
2. **We are not locked to `sso_polar`.** The server adds a plane-change burn after insertion.
   From SaxaVord at azimuth 90, `leo_return` is reachable with >= 10.8 t spare (24 dispersion
   cases). `mission.py run --dest leo_return --azimuth 90` now passes the policy check.
   It is worth doing only while `leo_return` is clean, which it is not right now.
3. **`leo_freeflyer` via a rival's pad is the only positive satellite option now.** Alcantara
   (lst-38622, $3,800/launch, lat -2.4) reaches it directly with 20.7 t spare in the sim. EV
   +$102k central (+$84k to +$502k), $480k at risk, 2,582-tick payback. Two parts are
   unproven: building at a rival's pad, and our launch code, which assumes SaxaVord for fuel, corridor
   and build node. Thin margin: one crash there wipes it out.
4. **Waiting has a price, and the loop prints it.** Each tick of delay costs about $200-250
   of income. A test stand pays when it lowers loss odds by more than fee / money at risk
   (0.17% for the $750 autonomy stand, 0.45% for the $2,000 flight stand).
5. **Cheap income keeps running.** Pad $799 and dish $19 are listed; utility revenue is rising.
   Watch `/v1/rfps` for a new wave (none open now).

## The loop
```
observe (free: recorder SQLite + /v1/catalog) -> score every option -> decide -> propose
   every 20 s                  EV, range, delay cost,       code picks;     deploy command
                               payback, money at risk       Claude only     for a human
                                                            on triggers
```
- **Score:** walks every remaining tick: income = yield x price x health; health falls with the
  node's debris (measured 0.03/tick per 166 t) plus base wear (<= 0.0001/tick, autonomy stands
  held 1.00 for 72 ticks); price follows the documented demand curve with supply growth in
  three cases (flat, central, trend) and the 0.25x floor; EV = p x (income + 1.10x asset
  still alive) - cost.
- **Lessons first:** hard rules block options before scoring or any model sees them.
- **Claude** (`claude-opus-5-5`, low effort, JSON schema output) is called only when the best
  option changes, price moves >10%, an asset is lost, a new RFP appears or an alert fires; at
  most every 5 minutes and within `--llm-budget` dollars. Code rejects any pick that is blocked,
  unknown or breaks the cash floor. Untrusted team messages never reach it.
- **Deploy** stays a human step: the loop prints the exact `control/mission.py` command;
  `mission.py` needs `--approve build` / `--approve launch` and runs `control/policy.py` first.

```bash
.venv/bin/python agents/strategist.py assess            # one pass, free
.venv/bin/python -u agents/strategist.py loop --llm     # every 20 s, Claude on triggers
```
Outputs: `data/strategy_status.json` (latest pass, for the status page), `data/directives.jsonl`
(every decision). `--llm` needs `ANTHROPIC_API_KEY` in `.env` (empty today: the loop runs
deterministic only and says so).

## Assumptions to replace with measurements
- LEO yield 1.49 MWh/tick is the playbook estimate, not measured.
- Debris wear is assumed linear in tonnes; the only point is 3%/tick at 166 t.
- Route success odds (0.90 / 0.80 / 0.65) are judgment, not data.
