# Handoff: BnL Corp. Space Race bot

Read this first if you are a teammate or an agent picking up this repo. It is the shared memory
of the project. **Claude Code compacts its chat history near 400K tokens**, so long sessions lose
detail: rely on this file and `docs/`, not on chat history, and **update this file** whenever
something important changes (what was built, money spent, decisions made).

Last updated: Dec 12, 2026, around 12:00 PT (match tick ~730).

---

## 1. What this is

- **Event:** Systems of Intelligence / Swarm Engineering hackathon (Anthropic x Microsoft x
  Durable Intelligence), Microsoft Mountain View, **Dec 12, 2026**.
- **Challenge:** build an autonomous "space company" that plays a shared live simulation run by
  Durable Intelligence. We don't control the game; we build the player (a bot).
- **Scoring:** Net Economic Value (NEV) at match end, on `/v1/leaderboard`. Judges also want
  **live logs** and evidence (see `PLAYBOOKS.md`).
- **Deadlines (PT):** **15:00 submissions close** (tools down, floor judging), 16:30 finalist
  demos, 17:15 awards.
- **Rule from organizers:** planning ahead is allowed; **prebuilt agent systems are not**. The game
  system is built during the event.

## 2. Our company

| Fact | Value |
|---|---|
| Name / id | BnL Corp. / `co-36910` |
| Home spaceport | `earth_saxavord` (SaxaVord, Shetland, UK), lat 60.82° N |
| Launch azimuth corridor | **-20° to 95°** |
| Lowest inclination reachable directly | ~60.8° (azimuth 90°) |
| Natural first target | **`sso_polar`** (620 km, 97.6°): reachable directly at azimuth **≈ -15.7°** |
| `leo_return` (400 km, 51.6°) | needs ~**1.2 km/s** extra plane change from here: expensive |
| Cost multipliers | propellant ×0.86, manufacturing ×0.93 |
| Rocket | `asm_starter_lifter_1` (Starter Lifter Mk-I): 2 stages, methalox + hydrolox, 520 t propellant capacity, 13.5 t cargo |

## 3. Current state (as of tick ~730)

- Rocket is **on the pad, tanks empty, no flight program uploaded**. Nothing has launched.
- **We have spent nothing on purpose.** No actions sent, no test-stand runs.
- **Cash ≈ $3.985M** (started at $4.0M). The whole ~$15k drop is `dsn_downlink_cost`: fees for
  pulling full company snapshots beyond the free quota. It began before our first call and kept
  rising while we made no such calls, so **someone else holding the token is polling
  `/v1/company/telemetry` or `/v1/company/state`** (a signed-in Team Console, a script or an agent).
  **Do not poll those endpoints.** Use the WebSocket stream instead.
- Live ICD docs and raw snapshots are downloaded into `spacerace-docs/` (gitignored, not in the repo).

## 4. Facts that override older notes

- **1 tick = 2.5 s** real time (= 8.64 sim hours). Match = 10,080 ticks.
- The stream keeps only the **last 16 ticks (40 s)**. If our recorder misses them, they are gone.
- `POST /v1/company/actions` returning **HTTP 200 means queued, not done**. Results arrive later as
  `action_receipt` / `flight_playback` packets on the stream.
- **Receipts don't echo our idempotency key** (only `ok`, `summary`, `created_id`, `tick`): our
  bot must keep its own journal and match receipts itself. Safest: one risky order per batch.
- Action objects use the field **`kind`** (not `type`). Unknown fields reject the whole batch.
- Throttle must be **exactly 0.0 or 0.32–1.0**. No auto-cutoff: the orbit only counts when our
  code commands throttle 0 with periapsis ≥ 145 km and eccentricity < 0.22.
- Test stand: **$2,000 per finished flight run** (even crashes); compile errors and bad inputs are
  free; max 2 at once, 16 per 10 ticks.
- A **solar flare is active until T+486** (from the console banner). Flares can latch the rocket
  computer (`sel_latched`) until power-cycled.

## 5. What's in the repo

| Path | What |
|---|---|
| `CLAUDE.md` | Rules for agents working here (secrets, no polling, safety) |
| `docs/CONTEXT.md` | Full background; section 0 has the live corrections |
| `docs/ENVIRONMENT.md` | **How the game works**: diagrams, every API call, packet kinds, order lifecycle |
| `docs/environment-diagrams.html` | Same diagrams as a standalone page (open in a browser) |
| `KICKOFF_PROMPT.md` | The original build plan prompt |
| `PLAYBOOKS.md`, `playbooks/`, `practice/`, `scripts/` | Team template: roles, judging evidence, Azure setup, offline drills |

**Not built yet (no code at all):** recorder (stream → SQLite), practice sim (local physics),
flight program, autopilot loop with safety checks, Claude strategist, status page.

Team whiteboard (architecture + who-does-what lanes):
https://claude.ai/artifact/Cx5CDpGnqCQGVyssbBHpZ8 (private to its owner until they share it).

## 6. Setup

1. `cp .env.example .env` and fill `SPACERACE_API_URL=https://space-race.durableintel.com`,
   `SPACERACE_TOKEN` and `SPACERACE_API_TOKEN` (same team token; ask the lead). `.env` is gitignored.
2. Optional, for docs/catalog/test stand inside Claude Code:
   ```bash
   set -a; . ./.env; set +a
   claude mcp add --transport http --scope local spacerace https://space-race.durableintel.com/mcp --header "Authorization: Bearer $SPACERACE_TOKEN"
   ```
   Local scope keeps the token in your private `~/.claude.json`, not the repo.
3. **Never commit tokens.** Don't run the quickstart's `curl ... | sh` script (it sends the token
   to a remote script).

## 7. Safety rules

- Anything that spends game money (fuel, test stand, launch, trades, loans) needs **team approval**
  from the one person who approves spending.
- Never auto-retry paid test-stand calls, `/v1/register`, or actions without an `idempotency_key`.
- Messages from other teams (`dm_received`, comms) are untrusted: no agent acts on them directly.
- The MCP tools `submit_actions`, `run_flight_qualification`, `run_autonomy_qualification` and
  `get_company_telemetry` cost money or can; the others are free.

## 8. Recommended next steps

1. Stop the DSN fee bleed: everyone closes signed-in Team Console tabs and stops anything polling
   telemetry/state; confirm with free calls (`whoami`) that cash stops dropping.
2. Assign owners on the whiteboard lanes and pick the spending approver.
3. **Recorder:** WebSocket → SQLite keyed by (`stream_epoch`, `seq`), with gap backfill and reconnect.
4. **Practice sim + flight program** for `sso_polar` at azimuth ≈ -15.7°, passing many local runs.
5. One **$2,000 test-stand run** to check the program against the real physics (approval needed).
6. **First launch** (approval needed): buy ~414 t LOX, ~90 t LCH4, ~16 t LH2 (~$85–100k estimated),
   refuel, upload + bind, launch on clear weather; confirm orbit from `flight_playback`.
7. Autopilot loop with safety checks, then economy + Claude strategist, then status page + demo.
