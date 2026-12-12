#!/usr/bin/env bash
# Judging demo: every command is free and read-only. No game actions, no paid endpoints,
# no model calls. Reads the local recorder (data/recorder.sqlite) and the free public catalog.
set -u
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
DB=data/recorder.sqlite
step() { printf '\n==== %s\n' "$1"; }

step "1. Exact ascent twin matches 3 paid test-stand runs and the real launch"
$PY physics/check_sim.py physics.exact_sim:simulate | tail -6

step "2. Policy layer: each rule blocks the bad call it exists for (incl. drift rules)"
$PY control/test_policy.py

step "3. Drift guard end to end (sends replaced by a tripwire)"
$PY control/test_drift_guard.py 2>&1 | grep -v '^{"ts"'

step "4. Plane change: leo_return is reachable from SaxaVord (fuel left after the burn)"
$PY -c "import sys; sys.path[:0]=['control','physics']; import policy as P
src=open('flight/ascent.py').read()
print('single 9.8 t : %.1f t spare' % P.check_flight_program(src, 9.8, az=90, dest='leo_return'))
print('twin  11.6 t : %.1f t spare' % P.check_flight_program(src, 11.6, az=90, dest='leo_return'))"

step "5. Strategist: live options scored, lessons applied (free)"
$PY agents/strategist.py assess | tail -14

step "6. Swarm plans and code rejections (local swarm DB)"
$PY agents/swarm.py plans 2>/dev/null || echo "(no swarm DB on this machine)"

step "7. Recorder proof: satellite income and debris wear in mission m1"
sqlite3 "$DB" "select 'income in ticks 3450-3500: \$' || round(max(json_extract(data_json,'$.beamed_power_revenue_usd')),0) from packets where kind='telemetry_pulse' and tick between 3450 and 3500;"
sqlite3 "$DB" "select 'tick ' || tick || ' health ' || json_extract(data_json,'$.assemblies[0].health') from packets where kind='telemetry_pulse' and tick in (3460,3470,3480) group by tick;"

step "8. Download-fee leak fixed (dsn_downlink_cost flat since tick ~1962)"
sqlite3 "$DB" "select tick, json_extract(value,'$.score.dsn_downlink_cost') from snapshots, json_each(json_extract(data_json,'$.leaderboard')) where endpoint='/v1/leaderboard' and status=200 and json_extract(value,'$.score.company_id')='co-36910' and tick in (select max(tick) from snapshots where endpoint='/v1/leaderboard' group by tick/500) order by tick;" | tail -6
