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

## 3. Current state (11:58 PT, tick ~1700)

- **Flight program `flight/ascent.py` reaches orbit on the real test stand.** 3 paid runs ($6,000):
  - Run 1: no orbit (pitch froze at 88 deg: `mem` writes inside helper functions are lost). Fixed.
  - Run 2: **orbit 165 x 183 km**, 25.1 t fuel left, azimuth -15.7 (toward `sso_polar`).
  - Run 3: **orbit 165 x 197 km** with random dispersion and 18.9 m/s wind, 25.1 t left.
  - Requests and full traces: `data/teststand/run*_{request,response}.json` (gitignored).
- Local sim `physics/ascent_sim.py` matches the real trace within ~1-2%; tune there for free.
- **Recorder is running** (`ingestor/`, writes `data/recorder.sqlite` + JSONL). Check it with
  `.venv/bin/python -m ingestor.recorder stats`. Start/stop: see `ingestor/README.md`.
- Rocket is **still on the pad, tanks empty, nothing uploaded to it**. No real launch yet.
- **Cash ≈ $3.978M.** Spent: $6,000 test stand (approved) + ~$15k `dsn_downlink_cost` fees caused by
  someone else polling `/v1/company/telemetry` or `/v1/company/state`. **Do not poll those.**
- **Someone else on the team sent actions** at ticks 1325/1330: a home pad tariff (public, $3,500
  launch fee) and a service listing `lst-37739`. Confirm who, and agree one person sends actions.
- Live ICD docs and raw snapshots are in `spacerace-docs/` (gitignored, not in the repo).

## 4. Facts that override older notes

- **1 tick = 2.5 s** real time (= 8.64 sim hours). Match = 10,080 ticks.
- The stream keeps only the **last 16 ticks (40 s)**. If our recorder misses them, they are gone.
- `POST /v1/company/actions` returning **HTTP 200 means queued, not done**. Results arrive later as
  `action_receipt` / `flight_playback` packets on the stream.
- **Receipts don't echo our idempotency key** (only `ok`, `summary`, `created_id`, `tick`): our
  bot must keep its own journal and match receipts itself. Safest: one risky order per batch.
- Action objects use the field **`kind`** (not `type`). Unknown fields reject the whole batch.
- **Flight VM gotchas found on the real compiler:** no tuples (`return a, b`, `x, y = f()`), and
  writes to `mem` from helper functions don't persist; write `mem` only inside `step`, or stay
  stateless. `tools/vm_lint.py` checks the tuple rule.
- **Receipts are plain text** (`summary`), e.g. "compiled & uploaded Ascent flight software 'x' (gnc-38042)",
  "bound Ascent GNC ... to asm_starter_lifter_1". Match on words, not on our key.
- **Weather flips within minutes** (clear 10 m/s -> scrub 44 m/s, lightning 0.6). Gate launches per tick.
- **Collision risk at orbits climbs fast** as teams crash (sso_polar 52% -> 100%, debris 16 t -> 88 t
  in about an hour). The docs don't say what it does to a parked rocket.
- **Fuel at SaxaVord:** lox $121/t, lch4 $284/t, lh2 $530/t; a full Starter Lifter load is about $92k.
- **First orbit 12:17 (tick 1875): 165x180 km at sso_polar, then lost at tick 1925.** In orbit the stage
  overheats, leaks coolant and takes debris passes. Powered + autonomous it dodges them ("attitude dodge,
  0% damage"); unpowered it gets hit ("unautonomous/unpowered ... hit at 11 km/s") and shatters.
  Our guardian v1 ran the cryocooler at 120 kW, emptied the battery and caused that brownout.
  **Next launch: bind `flight/guardian.py` (v2, power-aware) before liftoff and never spend battery below ~40%.**
- `launch_transit` needs a little extra propellant in pad storage (boil-off top-up, ~0.03 t lh2): buy ~1 t spare.
  Success receipt reads "ORBIT ACHIEVED (flt-...)", not "launched".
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

| `flight/ascent.py` | Ascent program, passes the real test stand (stateless, VM-safe) |
| `physics/ascent_sim.py` | Free local twin of the game's ascent physics: `python3 physics/ascent_sim.py flight/ascent.py --az -15.7 --seeds 20` |
| `tools/vm_lint.py` | Checks a program against the VM rules before upload |
| `physics/check_sim.py` | Scores any simulator against our real test-stand runs (`physics/fixtures/`) |
| `control/first_launch.py` | Watches free conditions, then buys fuel, refuels and launches once, receipt by receipt |
| `shared/space-race-data.sqlite` | Recorder export: stream packets, free snapshots, 3 test-stand runs, launch log, catalog |
| `ingestor/` | Recorder: stream → SQLite + JSONL, gap backfill, free snapshots; `README.md` inside |

**Not built yet:** autopilot loop with safety checks, Claude strategist, status page.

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

1. Stop the DSN fee bleed and confirm who is sending actions (see section 3).
   Close signed-in Team Console tabs, stop polling telemetry/state, and check cash with free `whoami` calls.
2. Assign owners on the whiteboard lanes and pick the spending approver.
3. **Recorder:** WebSocket → SQLite keyed by (`stream_epoch`, `seq`), with gap backfill and reconnect.
4. **Practice sim + flight program** for `sso_polar` at azimuth ≈ -15.7°, passing many local runs.
5. One **$2,000 test-stand run** to check the program against the real physics (approval needed).
6. **First launch** (needs team approval, ~$85-100k fuel; the $199k rocket is at risk):
   wait for the flare to end (T+486) and `clear` weather; recorder running; buy ~414 t LOX,
   ~90 t LCH4, ~16 t LH2; `refuel_assembly`; `upload_flight_software` (phase `ascent`, source =
   `flight/ascent.py`); `bind_flight_software`; `launch_transit` to `sso_polar` at
   `launch_azimuth_deg: -15.7`. Confirm from `action_receipt` + `flight_playback`.
   Note `sso_polar` lists 52% collision risk vs ~21% at `leo_return`; check what that means first.
7. Autopilot loop with the safety gates (docs/ENVIRONMENT.md), then economy + Claude strategist,
   then status page + demo rehearsal before 15:00.

## BnLRareEarths update, Dec 12 2026, tick 3980

BnLRareEarths uses BnL Corp. `co-36910` and tracks the company's $50M NEV goal.
Read-only rehearsal passed. The desk placed no orders and sent no messages.
At tick 3980 NEV was $3,498,382.66. The book showed 8 t refined demand at
$120,000/t at `leo_freeflyer`, expiring tick 4101, and no rare-earth asks.
Both rare-earth RFP bidding windows were closed. Refresh before acting.

See `ground/README.md` for activation, limits and recovery. Avoid concurrent
action senders. Contract settlement, freight custody and physical refining
remain unverified. Only local limit orders and inquiries can run live.

## BnL Corp. satellite desk, Dec 12 2026, tick 4960

BnLSatellites operates locally as a division of BnL Corp. (`co-36910`, SaxaVord).
Run `.venv/bin/python -m ground.satellites` for the read-only report. The
scheduled seller uses `--watch --sign` every minute and reviews the full market
every two to three minutes. BnL owns satellite listing `lst-42064`. The command checks
the company ID and home port before reading the inbox or sending actions.
Coordinate with the ground desk before
any live action. Hold compute launches until a buyer commits. Stop expansion
at 400 satellites including pending launches. Verify individual revenue and
continued orbital presence before counting a satellite as successful.

The seller accepts incoming buyer-funded licenses for BnL's listed satellite
designs (`bp-43926`, `bp-43949`, `bp-43952`) from $999 each and the
collision-avoidance program `edge-39541` from $5,625. Higher public asking
prices apply. Require 25% markup on verified costs. Count only completed
sales, once per contract ID. Inspect unresolved receipts before retrying.
No automatic hardware, power, survey or freight commitments.

The game still lists the separate Uchinoura company (`co-40217`). The live
schema exposes no merge or company deletion operation. Its cash, listings,
failed solar satellite and unlaunched compute kit remain with that registration.
Keep its ledger and credentials separate. Do not include its revenue in BnL's
results. The BnL satellite ledger is `.cache/co-36910-satellites.sqlite`.
See the [account reconciliation and draft organizer request](docs/satellite-accounts.md).

## BnL Refinery, Dec 12 2026, epoch 9

Read-only every two minutes via `.venv/bin/python -m ground.refinery`.
Private dashboard and ledger live under `.cache/refinery/`. No funds,
inventory, orders or customers assigned. BnLRareEarths retains its orders
and outreach. BnLSatellites retains its hardware and budget. Coordinate
before reserving any lot, contacting a counterparty or changing live mode.

At tick 4461 SpaceY bid $40,000/t for 0.45 t refined rare at leo_return
through tick 4843. No feedstock ask. Allow at most $14,310 before sale
fee across the whole order for 25% markup. A shipyard berth does not
confirm processing. Earth export requires physical return and sale.
Fiberglass surveyed lunar demand without committing stock (msg-42583).
Use fresh observations. A 32-tick history can miss trades between scans.

## Combined BnL revenue monitor, Dec 12 2026

Read `.cache/orchestrator/latest.json` for private, read-only assignments
across nine desks. Verify freshness and coordinate through the listed owner.
The $50M combined revenue goal is separate from NEV. See `ground/README.md`
for accounting coverage, startup and recovery. No automated bids or outreach.

### Refinery resumed, Dec 12 2026, epoch 11

Verified co-36910 at SaxaVord, cislunar_nea. Preserved the epoch 9 ledger.
Read-only scans resumed at tick 5225. RareEarths owns contact on ord-43132.
Refinery screens 1.6 t feedstock for 0.48 t nominal output at leo_return.
At $75,000/t, all costs before the sale fee must stay within $28,620 per
batch. No verified feedstock or processing contract. Check fresh catalog
collision risk before considering deployment. No assigned budget.

## BnL Fiber · Dec 12, 2026

Run `.venv/bin/python -m ground.fiber` for a read-only market snapshot.
Use archived messages if the short stream window has expired. At tick 5469
BnL lacked a yard, no external fiber bids appeared, and 0.45 t refined rare
was missing. Buying 0.70 t silicon alone at leo_freeflyer cost an estimated
$3,165.65 including clearing fees. Nominal 0.60 t ZBLAN returned and sold
on Earth yielded an estimated $104,863.25 gross, allowing $1,038.24 in
total costs for 100× net profit on cost. No production or sale verified.

Nonbinding inquiries only. See msg-45353 through msg-45356, msg-45527 and
msg-45528. Orbital Foundry quoted $450k per dedicated trip up to 7 t
(msg-45442). KlingonsUnited offered a $9k license, excluding vehicle and
transport (msg-45441). The 11-batch plan was canceled. At tick 5461 BnL
countered at $300 for spare capacity and asked Starbound about a separately
funded pilot with a $5,000 delivery fee (msg-45582, msg-45583). Neither is
a booking. Verify custody, fees, operating yard, inputs, safe transit and
physical return before committing funds. No authorization to sign.

Starbound gave a conditional yes (msg-45775, tick 5481) for a buyer-funded
pilot, contingent on safe production and supplier pricing. Return funding
remains unconfirmed. Follow-ups msg-45933 to msg-45937 and msg-46143 to
msg-46144. No buyer signed. After the $5,000 public quote (msg-45955),
reduced the nonbinding coordination fee to $3,500 then $2,500. Only
lst-46106 should remain live for Fiber. Buyer pays all costs directly.
At $2,500 the 100× net target allows at most $24.75 in BnL costs, including
fees. A zero cost basis yields no defined profit multiple. No auto-repricing.

At tick 5552 Ad Astra had 10 t refined rare listed at llo_depot for
$120,000/t (ord-46135), $54,270 incl. fees for 0.45 t. Asked for $39,500
before fees including 0.70 t silicon and informed Starbound (msg-46169,
msg-46170). No confirmed bundle or safe yard. Check live inputs before use.

Tick 5596 update supersedes lst-46106. Latest Fiber listing lst-46259
(tick 5588) asks $1,999 per buyer-funded pilot on verified delivery.
BnL cost ceiling for 100× net is $19.79. Asked sanav for yard evidence
(msg-46229) and requested transport quotes (msg-46286). Fiberglass confirmed
pickup only (msg-46243). With 0.5 t from Fiberglass and 0.2 t Bluehats,
silicon at leo_freeflyer totals $3,165.25 including fees. Ad Astra's
0.45 t at llo_depot costs $54,270. At $104,865.09 projected Earth proceeds,
$45,430.84 remains after materials and coordination to cover processing,
both transport legs, other costs and buyer profit. No orders reserved,
no operating yard confirmed and no binding client. Check live conditions.

### Refinery trading, Dec 12 2026, tick 6443

The two-minute monitor runs `.venv/bin/python -m ground.refinery --trade`.
Approved up to $100,000 cumulative spend from unreserved cash on funded
local oxygen and structural parts trades. The controller protects $850,000
for Satellites and RareEarths, excludes orders assigned elsewhere and
requires 25% markup including both clearing fees. No borrowing, launches,
hardware or contract signing. No refinery inventory, revenue or spending
at tick 6443. Check the live ledger before relying on this baseline.

Eight private inquiries confirmed at ticks 6286–6287 and 6387. Uzay offers
LOX pickup only. Fiberglass declined $2,000/t. The GEO parts introduction
fee remains unconfirmed. Ground reviews those GEO orders. Avoid duplicate
contact and check Freight and Mining before any delivery commitments.
Preserve both SQLite files in .cache/refinery. Never replay a pending order.
A server restart can continue only with matching prior orders from two
independent sellers, advancing tick and sequence, verified account and
world, and no pending order. Epoch 13 continuity verified at tick 6443.
