# BnL swarm (agents/swarm.py)

Implements `bnl-swarm-workflow.pdf` locally: AI proposes, code checks, the team approves,
`control/mission.py` is the only sender.

| Role | Runs on | Job | May touch |
|---|---|---|---|
| Scout | `claude-haiku-5-5`, low effort | What changed: clean orbits, prices, competitors, listings | Recorder DB + free catalog (read) |
| Designer | `claude-sonnet-5-5`, medium | 3-4 satellite configs from catalog parts for the brain's goal | Parts table only |
| Tester | plain code | Mass/heat/power balance, exact_sim ascent + plane change, orbit_sim survival, EV to match end | Local sims |
| Strategist (brain) | `claude-fable-5-2`, medium | One plan with a price tag, next goal for the Designer, one question for the team | Writes plans to `data/swarm.sqlite` |
| Executor | `control/mission.py` | Sends actions after a human `--approve`, through `control/policy.py` | The only holder of the game token |

One cycle: Scout and Designer run in parallel (~10 s) -> Tester (~3 s) -> brain (~30-60 s).
The brain is skipped when the best tested design, route and price band are unchanged, so a
quiet loop costs only Scout + Designer. Cost so far: about $0.12 per full cycle; `--budget`
caps the total.

Code checks every model output: parts exist, one orbital frame, mass <= 13.5 t, heat <= rejection,
power covers draw + 15 kW repair, the design passed the sims, budget >= tested cost, and cash
stays above the team floor (`data/policy.json`). Listings and messages from other teams reach
models only inside `<untrusted>` tags.

## Run
```bash
.venv/bin/python -u agents/swarm.py loop --every 120 --budget 5
.venv/bin/python agents/swarm.py plans
.venv/bin/python agents/swarm.py approve 2 --by ori --note "ok up to $510k"
.venv/bin/python agents/swarm.py reject 2 --by ori --note "wait for weather"
# after approval (and a floor the team agreed on):
.venv/bin/python control/mission.py run --name m2 --design twin --dest leo_return --azimuth 90
.venv/bin/python control/mission.py run --name m2 --approve build --approve launch
```
Approvers are the names in `TEAM` in `agents/swarm.py` (edit to your five). Set
`DISCORD_WEBHOOK_URL` in `.env` to post plans to the team channel; replies there are not read
yet (no bot), so approve from the command line.

## First results (tick ~4150)
- **Twin-transmitter bus** (frame + 2 x 420 kW transmitters + radiator, 11.6 t, $179k parts) to
  `leo_return` from SaxaVord at azimuth 90: EV **+$793k** (trend +$784k, flat +$1.48M), 8.5 t fuel
  spare after the plane change, payback ~1,380 ticks. The flown single-transmitter design scores
  +$212k on the same route. Launch cost (~$320k) does not grow with payload, so a second transmitter
  nearly doubles income per launch.
- It costs $499k; cash $3.49M leaves $494k above the $3.0M floor. The brain asks the team for
  a ~$15k floor exception. That is a team decision.
- Wired: `control/designs.py` holds the flyable designs (`single` = bp-38959, `twin` = frame +
  2 transmitters + radiator). `mission.py --design twin` registers the blueprint (free step),
  builds it insured, flies 11.6 t and checks fuel after the plane change. Approving a swarm plan
  prints the exact command. Preflight blocks it while cash minus ~$503k is under the floor in
  `data/policy.json` (team decision). Never flown: first live use of the new blueprint.
- A design without a radiator (heat 139 kW vs 78 kW) passed
  `orbit_sim` and was caught only by the new balance check: treat orbit_sim as rough.
- `leo_return` debris swings (0 -> 10.5 -> 0 t within ~20 minutes): re-check right before launch.

## Drift guard (policy rule 6)
Ticks are 2.5 s, so a decision can go stale while we wait for weather or a build. When a human
passes `--approve`, `mission.py` records the conditions it was made on: tick, destination debris
and collision risk, beamed price, cash, and the plan's re-scored EV (`control/conditions.py`,
plain code, ~0.5 s with a catalog no older than 5 s). Every money-committing send (build, fuel buy,
refuel, Earth launch) goes through `first_launch.post_actions`, which re-reads the conditions and
calls `policy.check_drift`. It stops, sends nothing, and asks for a fresh `--approve` when:

| Rule | Default (`data/policy.json` "drift") |
|---|---|
| Decision too old | > 240 ticks (10 min) |
| Debris at the destination | > 20 t, or up more than 1 t |
| Collision risk | up more than 30 points |
| Beamed price | down more than 20% |
| Plan EV | below $0, or below half the approved EV |
| Destination | different from the approved one |

Protective actions (deploy_kit, bind, upload, set_policy, repack) are never held back, so a
satellite in orbit is always protected. A commit with no guard (running `first_launch.py`
directly) is refused: paid steps go through `mission.py`. Every check is logged as
`drift_check` in `data/first_launch.log` and in the mission journal (`mission.py status` shows the last three).
