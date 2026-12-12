# BnL playbook (Dec 12, 13:15, tick ~3170)

What we learned from five parallel test agents plus two paid tests, and what to execute.
Status of the launch itself: `python3 control/mission.py status`.

## Where we stand
- Cash $3.887M, rank 42 of 67, nothing in orbit. Ranks 5-24 sit idle at $4.159M.
  **+$271k of net value moves us from rank 42 to about rank 5.** Only ranks 1-3 grow fast
  ($2k-18k per tick, all from orbital assets).
- Server is v18.3 (our saved docs were v18.4). One sensor we used is gone
  (`body_mu_m3_s2`); the server now also cuts the engine itself once the orbit is stable.

## Ranked moves
1. **Launch one power-beaming satellite** (`bp-38959`: frame + transmitter + battery +
   radiator, 9.8 t) from SaxaVord to `sso_polar`. Cost about $447k (insured builds $352k,
   fuel $95k). Income about $1,070 per tick at today's $362/MWh. Break-even on net value
   after about 300 ticks (13 min); rank ~5 after about 560 ticks (25 min) if it survives.
2. **Done: $2,000 flight test** of the new ascent program with 9.8 t on board (run 6).
   It reached orbit and the exact sim still matches the v18.3 server. Test spend $11,500
   of the $12,000 approved.
3. **Keep the dish cheapest and the pad listed.** Dish income is about $12 per tick at $23
   per pass; it was near zero at $35 once rivals undercut. Not enough alone.
4. **Do not** launch compute (price $176, market 3.9x oversupplied), sell software (29
   listings, no visible sales), or change launch site for this flight (see below).

## What must go right, and what we know
| Risk | Evidence | Status |
|---|---|---|
| Ascent with payload on v18.3 | Test-stand run 6 (13:20): orbit 165 x 207 km with 9.8 t, 15.8 t fuel left. Exact sim matches every number to 1e-16 | Verified on the live stand |
| Program crashes on a missing sensor | Now flies with any single sensor missing, down to 3 sensors | Sim only |
| Debris | Stand rule: a pass every 5 ticks; hit unless `evade_conjunction` is set that tick. Guardian v3 sets it every tick: 14 of 14 avoided in an offline replay that reproduces the paid run | Dodging showed no power cost |
| Brownout (killed rocket 1) | Cryocooler now always off; heater capped to spare power | Sim 20/20 over 2,800 ticks |
| Gap before the caretaker is bound | Can only bind after `deploy_kit`. Sim survives 1-8 ticks unbound, dies at 12 | Receipt wording for deploy unknown; code retries 5 times |
| Income is automatic | Docs: transmitter sells into `beamed_energy`. No doc line says a target is needed | Unproven until `beamed_power_revenue_usd` > 0 |
| Second coolant leak | Fatal in every design in the sim | Never observed; accepted |
| Price falls | Supply went 14 to 62 MWh in 600 ticks; price $447 to $362 | Each tick of delay costs income |

## Launch site
- From SaxaVord (60.8 N) only `sso_polar` is direct; it also pays best (coupling 0.88, sun 93%).
- `leo_return` (risk 38%) and `leo_freeflyer` (risk 11%) need a rival's pad at lower latitude
  (Vandenberg lists $400 per launch) and pay about half ($540 per tick). Building at a
  rival's spaceport is untested. Risk readings swing (`meo_ring` went 1.4% to 72% today).
- Raising to `meo_ring` or `geo_ring` needs 3.3-4.6 km/s; the stage has 2.5 km/s. Not possible.

## Friend's checklist
1. **Caretaker integrated?** Three real faults found and fixed: the old ascent program
   (crashes on v18.3) would have been re-bound to the new rocket; a failed bind on the spent
   stage would have stopped the satellite bind; the cryocooler could overheat the spent
   stage. Order is now: deploy, bind satellite (5 tries), bind stage, watch income.
2. **1 t spare hydrogen?** Fuel buy is now 16.7 t LH2 (15.7 fills the tank). The automatic
   1 t top-up retry on "insufficient" stays as a second line.
3. **Launch site?** Stay at SaxaVord for this flight (above).

## Guard rails
- `control/policy.py`: every paid call is checked in code first (server version, action
  fields, spend caps, cash floor, insurance, azimuth, flight program in the exact sim).
- `control/mission.py`: build and launch each need an explicit `--approve` from a human.
