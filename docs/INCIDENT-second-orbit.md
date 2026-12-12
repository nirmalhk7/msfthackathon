# Second orbit: satellite lost to debris shrapnel (Dec 12, 13:25-13:27, ticks 3437-3500)

Mission `m1` (journal: `data/mission_m1.json`). Rocket `asm-39854` (bnl-lifter-m1) carried
the power satellite kit `kit-39853` (blueprint `bp-38959`) to `sso_polar`.

## Outcome
- Launch worked: orbit 165 x 201 km with 9.8 t payload, 16.1 t fuel left (flt-39944).
- Satellite `asm-39987` deployed at tick 3454, caretaker bound at 3455, income started the
  same tick with no beam target set: **$15,522 in 31 ticks** (about $950 per tick at full
  health, falling with health).
- Satellite health fell a steady 3% per tick from its first tick and reached 4% at tick
  3485; it is gone from telemetry by tick 3500. The spent stage shattered at tick 3458.
- Cash $3,879,751 before the build, $3,484,222 after: **net loss about $395k**. No insurance
  payout has appeared for either in-orbit loss (both builds were insured; the deployed
  satellite reported `insured: false`). Rank 42 -> 48 of 70.

## What killed the satellite
- Every conjunction was dodged (9 of 9, "0% damage"), power ratio stayed 1.0, battery full.
- Health still fell 0.03 per tick. The assembly's `last_output_note` read
  `debris shrapnel (166.0t)`: wear from the debris mass at the node, which dodging does not
  stop. `sso_polar` held 61 t at tick 3012, 120 t at 3266, 166 t at 3470.
- From tick 3476 the thermal bus also ran away (339 -> 383 K, loop A pinhole leak 32 kPa
  per tick). Health was already 0.31 by then.
- `repack_assembly` was tried at tick 3484 and refused: health must be >= 50%.

## Our own faults
1. **Deploy was 16 ticks late.** The first `deploy_kit` went out at tick 3438, the same
   tick the rocket arrived; the kit was not yet "stowed" at the node and the code stopped
   instead of retrying. Deployed by hand at 3454. The kit took no damage while stowed.
2. **The caretaker browned out the spent stage.** Bound at tick 3439; the battery went
   60 -> 0 kWh in one tick (`auto_repair` commands 15 kW of repair on a craft with 4.5 kW of
   solar). Unpowered, it took 6 strikes and shattered, adding about 30 t of debris next to
   our satellite.
3. **No test covered shrapnel wear.** The autonomy stand's debris scenario has 16-21 t of
   debris and only models discrete passes. The survival agent ranked "debris wear" as the
   top unknown; we launched anyway.

## Facts for whoever goes next
- A stowed kit at a node is not damaged; a deployed craft at `sso_polar` loses about 3%
  health per tick at 166 t of debris, whatever its caretaker does. Do not deploy there.
- `deploy_kit` only works from the tick after the "arrived at ..." logistics event.
- `repack_assembly` needs health >= 50%: repack early (it would have saved the $118k asset).
- Beamed power income is automatic once `step_site` is bound: no target or tariff needed.
- Teammates' tools post actions on the same company; match receipts by content.
- `auto_repair` draws 15 kW: only enable it when generation covers it.
