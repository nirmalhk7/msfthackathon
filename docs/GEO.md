# GEO plan: groundwork (Dec 12, 14:30, tick ~4970). Nothing built, nothing spent.

## Why GEO
`geo_ring` debris 0.84 t (every reachable low orbit: 4-226 t). Playbook yield 3.63 MWh/tick per
transmitter (estimate, never measured) vs 1.49 in LEO. Strategist EV for ~$560k at risk:
-$124k at 40% success, +$94k at 60%, +$312k at 80%; payback ~1,570 ticks.

## The route
1. Build at **Alcantara** (lat -2.4) on SPAXZ's public pad (`lst-38622`, $3,800/launch, co-36980).
2. Launch az 90 to `leo_equatorial` (inc 2.4 vs 2.5: no plane change), carrying the packed GEO
   satellite + ~14 t hydrolox as `cargo`. Exact sim from Alcantara: 25 t payload leaves 5.7 t fuel,
   28 t leaves 2.9 t (6 dispersion cases each).
3. `deploy_kit`, bind the caretaker, `refuel_assembly` the satellite from the delivered cargo.
4. `launch_transit` to `geo_ring` with our own `tof_hours` (physics/transfer.py).

## Satellite `bp-43979` (registered, free)
frame_orbital + solar_power_transmitter + thruster + radiator: 9.2 t dry, $132k parts,
heat 79/222 kW, power 19.5/420 kW, 32 t tank space. Same transmitter count as `single`, which the
server built on Earth (the twin with two was refused: orbital shipyard).

## Transfer planner (physics/transfer.py)
Implements /docs/physics section 3 (J2000 elements, M = M0 + 2*pi*t/T, t = tick*8.64 h) + Lambert.
Self-check: one-period closure 0.0 km; Lambert = Hohmann 3.771 km/s on a test case.
```bash
.venv/bin/python physics/transfer.py leo_equatorial geo_ring --ticks 6 --dry 9.2
```
Tick 4953: best window 4.04 km/s (tof 4.45 h) = 13.8 t propellant at Isp 450; other departure
ticks 4.4-5.1 km/s, so departure timing matters. From `leo_return` it is 6.5 km/s: not viable.

## Open before spending (go/no-go)
| # | Question | Status |
|---|---|---|
| 1 | Satellite propellant to orbit | Docs: `launch_transit.cargo` + `refuel_assembly` from co-located node inventory. Likely OK, unverified |
| 2 | Build + launch at a rival's public pad | Docs: pads are "machine-payable" (`set_earth_pad_tariff`); no explicit rule for building there. **Unverified** |
| 3 | Server's transfer dv matches our eject+capture sum | Assumption; check the first receipt |
| 4 | Ascent code at Alcantara | Exact sim OK; `ROT_DEF` fallback is SaxaVord-only; needs one $2,000 stand at earth_alcantara |
| 5 | Wear at leo_equatorial (79 t) while refuelling/waiting | ~1.4%/tick; keep it to 1-3 ticks |
| 6 | GEO yield 3.63 MWh/tick | Playbook estimate |

Untrusted market notes (not acted on): a heavy-launcher blueprint licence `bp-38875` claims 63 t
to LEO; a company `co-40217` lists a "BnLSatellites" 9.8 t blueprint.
