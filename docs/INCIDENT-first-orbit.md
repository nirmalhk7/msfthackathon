# First orbit and loss of asm_starter_lifter_1 (Dec 12, 12:16–12:20 PT)

All raw data is in `shared/space-race-data.sqlite` (rebuild with `python3 tools/export_shared.py`).

## Timeline (game ticks, 1 tick = 2.5 s)

- 1846–1847: bought 414.1 t lox, 90.2 t lch4, 15.7 t lh2 ($93.1k); refueled to 520.0 t.
- 1849: `launch_transit` rejected: "insufficient lh2 at 'earth_saxavord': need 0.03t, have 0.00t". The pad wants a small boil-off top-up from node storage, beyond the full tanks.
- 1874: bought 1 t lh2 ($569); 1875: launch accepted.
- 1875: **ORBIT ACHIEVED** (flt-38202): 165.0 x 180.2 km, sso_polar, 25.5 t left, Max-Q 40.3 kPa, 5.2 g.
- 1877–1912: in-orbit faults with no site program bound: cryo ullage 315 kPa, coolant Loop-A leak (32 kPa/tick), EDAC SEUs (8), thermal bus 362 K. Health fell 1.00 → 0.44, about 1.6% per tick. Debris passes were still dodged ("attitude dodge executed, 0% damage").
- 1912: guardian v1 (`edge-38254`) bound. Health loss stopped and the bus cooled, but its 120 kW cryocooler emptied the 60 kWh battery (power_ratio 0.05).
- 1920–1921: "Hypervelocity debris strike ... unautonomous/unpowered ... health 29%", then 15%.
- 1925: "KESSLER ORBITAL COLLISION ... shattered at 10.6 km/s (772 GJ), +13.9 t debris". The assembly was gone; 1930: binding guardian v2 failed with "unknown assembly".

## What went wrong

- A spent stage parked in orbit decays on its own: thermal, coolant, cryo and radiation faults all arrive within about 40 ticks.
- Debris dodging only works while the assembly is powered and controlled. A brownout turns a 100% collision-risk node into hits.
- Our guardian v1 caused that brownout: cryocooler draw with no power budget. v2 (`flight/guardian.py`) cools only from spare solar power, cuts the cryocooler and throttles `duty_cycle` when the bus is above 335 K, and always commands `evade_conjunction`.
- The site program was bound after arrival. It should be bound before liftoff.

## For the simulator

- Real ascent traces: `physics/fixtures/teststand_runs.json` holds runs 2 and 3 (test stand) and run 4 (the live launch).
  `python3 physics/check_sim.py your_module:simulate` scores a sim against all three.
- Our sim is within 1.2% on the test-stand runs but **4.4% low on altitude early in the live launch** (2–4% during stage 1). It burned about 1% less propellant than the game. The live launch seems to apply its own dispersion (about +1% thrust), so model a dispersion rather than nominal.
- In-orbit thermal and cryo behavior (the part that killed us) isn't in our sim at all. The physics are in `/docs/physics` §5: T⁴ radiator, MLI leak, louver, Carnot ZBO COP, relief at 285 kPa. The real per-tick telemetry is in `packets` (kind `telemetry_pulse`, `assemblies[0]`: health, bus_temp_k, battery_kwh, power_ratio, fuel_t) and in `event` packets.
- The autonomy test stand is $750/run, 72 ticks max (`teststand_runs` row `auto1`: guardian v1, cryo_boiloff, survived). That stand did **not** reproduce the battery drain we hit in orbit.

## Useful queries

```sql
-- health/thermal/power per tick around the loss
select tick, json_extract(data_json,'$.assemblies[0].health') h, json_extract(data_json,'$.assemblies[0].bus_temp_k') bus,
       json_extract(data_json,'$.assemblies[0].battery_kwh') batt, json_extract(data_json,'$.assemblies[0].power_ratio') pwr
from packets where kind='telemetry_pulse' and tick between 1870 and 1930 order by tick;
-- every game event and receipt
select tick, kind, data_json from packets where kind in ('event','action_receipt','flight_playback') order by seq;
-- the real launch trace
select json_extract(data_json,'$.telemetry') from packets where kind='flight_playback';
-- our watcher's decisions
select ts, event, line_json from launch_log where file='first_launch.log' and event!='HOLD' order by id;
```
