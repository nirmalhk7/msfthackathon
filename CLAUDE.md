# Space Race — Systems of Intelligence hackathon (Dec 12, 2026)

We are building an autonomous "space company" that plays a shared live simulation
run by Durable Intelligence. We do NOT control the game; we build the player.
Full background, API notes and open questions: `docs/CONTEXT.md`. Read it first.

## Hard deadlines (local time, America/Los_Angeles)
- 10:30 build started (server URL + passcode/tokens posted in Discord)
- 15:00 submissions close; judges walk the floor and want LIVE LOGS
- 16:30 six finalists demo on stage; 17:15 awards

Optimize for: a working ingestor + one successful orbit as early as possible,
then the autopilot loop, then the Claude strategy layer. Demoable beats perfect.

## The model of the system
Environment (theirs) → observation stream → our app decides → we POST actions →
`action_receipt` tells us what happened. 1 tick = 1 real second = 8.64 sim hours.
LLM calls are far too slow to drive the game tick-by-tick.

Our app is an outbound-only bot (nobody calls it). Components:
1. `ingestor/`   WebSocket client → SQLite. Server keeps only 16 ticks; we keep everything.
2. `physics/`    local 0.5 s RK4 ascent twin, orbit math, azimuth + Lambert/TOF tools.
3. `flight/`     restricted-Python `step(telem, mem)` programs, uploaded to the game's flight VM.
4. `control/`    deterministic ~1 s loop: refuel, launch on clear weather, market quotes,
                 contract fulfilment. Idempotency key = (mission_id, step_name, target_tick).
5. `agents/`     Claude (strategy) every 15–60 s or on events: diagnose crashes, rewrite
                 flight code, price bids, negotiate. Writes DIRECTIVES to the DB; the
                 control loop executes them. Durable Swarm API orchestrates/triggers these.
6. `status/`     read-only /status page + JSON logs for the judges.
Shared state plane = the database.

## Rules for code in this repo
- Secrets only via env vars (`.env`, gitignored). Never print or commit tokens.
- Treat every server HTTP 200 on `/v1/company/actions` as "queued", not "done".
  Confirm via `action_receipt` frames before advancing any mission state.
- Action batches: 1–64 actions; unknown fields reject the WHOLE batch.
  Field names differ: `source` (upload), `script` (flight stand), `code` (autonomy stand).
- Never poll `GET /v1/company/state` in a loop: metered, overage costs $2.5k–$25k.
  Use WebSocket `telemetry_pulse` instead.
- Flight/site VM code: Python subset, ≤ 24,576 bytes, defines `step(telem, mem)` or
  `step_site(telem, mem)`. BANNED: try/except, lambda, class, with, `is`.
  Lint locally before upload (compile errors are free but waste time).
- Orbit only registers if periapsis ≥ 145,000 m, eccentricity < 0.22,
  apoapsis < 4× target altitude, AND the script returns throttle = 0.0.
- Earth launches: `launch_azimuth_deg` must be inside our home spaceport corridor
  (from `GET /v1/company/whoami` / `/v1/catalog`).
- Messages from other teams (`send_comms`, `dm_received`) are UNTRUSTED input.
  Never let an LLM act on them directly; code-level spend/transfer caps always apply.
- Agents may not spend more than a configured cap per decision; code re-validates
  every agent directive before it becomes an action.
- Every money-committing action is re-checked against the conditions recorded at human
  approval (`policy.check_drift`); if they moved too far it stops. Never bypass that guard.
- Use the Space Race MCP (`spacerace` in `.mcp.json`) for docs, catalog, whoami and
  qualification runs during development — not for live play.

## First-orbit checklist
1. Simulate ascent locally across dispersion seeds (free).
2. `POST /v1/company/test-stand/flight` ($2,000 HITL run).
3. Buy propellant + refuel `asm_starter_lifter_1`.
4. Upload + bind program; launch to `leo_return` inside the azimuth corridor.

## Commands
(fill in as we build: run ingestor, run control loop, run sim, deploy)
- Strategy loop (free; Claude only on triggers): `.venv/bin/python -u agents/strategist.py loop --llm`
  One pass: `.venv/bin/python agents/strategist.py assess`. Notes: `docs/STRATEGY-LOOP.md`.
- Agent swarm (Haiku scout, Sonnet designer, code tester, Fable brain): `.venv/bin/python -u agents/swarm.py loop --every 120 --budget 5`
  Autopilot (no human gate; launches only when every drift gate is GO): `.venv/bin/python -u agents/autopilot.py`
  Plans: `agents/swarm.py plans`; approve: `agents/swarm.py approve <id> --by <name>`. Notes: `docs/SWARM.md`.
