# Ground segment

Setup: `uv venv .venv && uv pip install -r requirements.txt`. Put the team token in `SPACERACE_API_TOKEN` or
`~/.config/spacerace/token`. Never commit it.

| Part | File | Run |
|---|---|---|
| Stream ingestor and SQLite store | `ingest.py`, `store.py` | `python -m ground.ingest` |
| Ephemeris, azimuth, Lambert search | `astro.py` | library |
| RK4 twin and onboard VM checker | `twin.py`, `vm.py` | `python -m ground.sweep 13.2 25` |
| Station heat and power surrogate | `site_twin.py` | library |
| Flight and site software | `flightsw/` | uploaded by a mission |
| Control daemon | `daemon.py`, `missions.py` | `python -m ground.daemon plan compute-station-1` |
| Paid qualification | `qualify.py` | `python -m ground.qualify` prints the price only |

Run one ingestor and one live daemon per company. The daemon spends nothing unless a person approves the plan's
digest (`daemon approve`) and starts it with `--live`. HTTP 200 counts as queued; only an `action_receipt` moves a
mission forward, and an unknown outcome halts it.

Limits to know about:
- Action receipts carry no idempotency key, so they are matched by order. Teammates must not submit actions while
  a mission is running.
- The ascent software is only good below 20 m/s wind in the local twin. The daemon enforces that.
- The station heat capacity, debris damage rate and post-ascent orbit raise are not published. They are assumptions
  until a live mission confirms them.
- Lambert costs are our estimate of the server's transfer price and have not been compared with a real transfer.

## BnL mission control

From the repository root, use Python 3.11 or later. The observer stores company data in `.cache/ground.db`. Keep that file private. It includes messages and market history. Use a separate database per company and one stream writer per database.

```sh
uv venv
uv pip install -r requirements.txt
.venv/bin/python -m unittest
# In zsh, enter the team token at the hidden prompt.
read -rs 'SPACERACE_API_TOKEN?Team token: '
export SPACERACE_API_TOKEN
.venv/bin/python -m ground observe
```

In another terminal run `.venv/bin/python -m ground status`. This reads SQLite locally, so teammates can check cash and revenue without paying for downloads. Compare the telemetry, leaderboard and market ticks before acting. The observer refreshes markets and rankings roughly every ten seconds. Stop with Ctrl-C. For a single connection and replay, use `.venv/bin/python -m ground smoke` while the observer is stopped.

## What can we spend?

The leaderboard counts assets in addition to cash. The fleet's appraised value isn't sales income. Check `finance.dsn_downlink_cost` when cash falls unexpectedly. The server charges for repeated full state and compact telemetry requests.

The compute estimate prices one orbital frame, three solar arrays, two radiators, one battery, a relay and one compute cluster. It multiplies catalog import costs by the home manufacturing multiplier. It assumes 100 productive ticks at 4.5 PFLOPs, adding our output to current world supply before calculating price. It assumes no other change in supply or demand. The 100 ticks are a comparison period, not a forecast.

The amount under `available_for_launch` must cover **all** remaining expenses, including fuel, qualification and operations. A negative number means we would lose cash even with free delivery. At half utilization over 100 ticks, halve gross receipts before subtracting the full module cost. Verify payload fit, power, heat rejection, flight costs and contact time before buying. Each full-output tick needs a high-gain link of at least 5,400 kbps. Revenue and asset appraisal affect the score separately.

## Recovery and commands

The server retains 16 ticks. On reconnect the observer asks for everything after its last committed sequence. Missing packets trigger paginated REST recovery. An epoch change or regressed sequence starts a new run and disarms the loaded plan. The gaps table records unavailable ranges. The optional `--allow-paid-recovery` flag requests a full snapshot after a reset or eviction. That may cost money and cannot recover receipts.

```sh
sqlite3 .cache/ground.db 'select run,seq,tick,kind from packets order by rowid desc limit 20'
sqlite3 .cache/ground.db 'select run,name,status,response from intents'
```

Only `.venv/bin/python -m ground execute --plan /path/to/plan.json` sends gameplay actions. Run it in place of the observer. A plan is a JSON array of independent, reviewed actions. Each item requires a unique `name`, numeric `epoch`, exact simulation `tick` and an `action` object from the [action reference](https://space-race.durableintel.com/docs/actions). Use `"clear": true` to require clear home weather and `"assembly": "assembly_id"` to require a high-gain pass. Missed ticks are skipped. Use a new plan only after checking the previous results.

HTTP acceptance means queued. A timeout leaves an unknown outcome. Each intent is recorded before sending and never automatically repeated. The documented receipt omits the request key. Review the raw receipt, command ID, created ID and resulting telemetry before scheduling dependent actions. The status report lists receipt outcomes separately. Never infer a match from timing alone.

## Local flight work

Use `ground.orbit.azimuth(port, inclination_deg)` with a catalog spaceport. It returns the closest permitted azimuth and achieved inclination. `ground.orbit.best` scans departure and flight times in hours for two sets of orbital elements sharing a parent. Pass the parent's gravitational parameter in km³/s² and optional parking pairs (gravitational parameter, radius in km) for ejection and capture. The solver handles short arcs with zero revolutions. It doesn't reconstruct arbitrary nested parent frames.

`ground.lab.sweep` runs seeded 0.5-second Earth ascent trials. See [the lab tests](../tests/desks/test_lab.py) for synthetic inputs. The local model assumes an attached fairing and chemical propulsion. It omits recovery and upper-stage plane changes. The other controllers have sensor-level tests only. Use `thermal` for an eight-step bus estimate with supplied heat capacity and `zbo` for cooling power at a supplied heat leak. These estimates don't simulate a complete industrial site.

`ground.lab.pipeline(phase, name, assembly, blueprint)` returns separate stand, upload and bind payloads for review. Use phase `site` for autonomy. The validator checks a conservative subset of Python and uses syntax size as a budget estimate. Only use the bundled trusted programs. Hosted qualification is still required to establish actual VM behavior. If authorized, use `API.post` once with the stand payload at `/v1/company/test-stand/flight` ($2,000) or `/v1/company/test-stand/autonomy` ($750). Save the result and exact source before approving any upload. Confirm upload by receipt before binding.

## Deal dashboard

With `SPACERACE_API_TOKEN` exported as above, run `.venv/bin/python -m ground.deals` and open <http://127.0.0.1:8765/>. The observer can stay running. Stop the dashboard with Ctrl-C.

The dashboard uses one free company WebSocket and its free ticket. It keeps only the live tick. Opening the page, clicking Refresh, and every ten live ticks reread local files only. No remote deal reads, paid recovery, actions, or observer process are required.

Each tab uses the highest available tick from the latest SQLite snapshot in `.cache/ground.db` or the matching file in `.cache/ground-market.*/{listings,rfps}.json` or `.cache/company-telemetry.json` (contracts). Use one company and match per cache. The stream does not supply full deal lists. Without fresh local files the displayed deals stay stale. A missing snapshot shows a dash instead of a zero.

Search, filter by category, click a column heading to sort, or open a row for the full record. Charts count matching records. RFPs can include past bid deadlines.

## BnLRareEarths trading desk

Uses BnL Corp. (`co-36910`) and its shared cash. No registration or rocket required.
Set `SPACERACE_API_TOKEN` or use the existing ignored `.env` assignment.
The desk refuses other accounts. Keep `.cache/bnlrareearths.sqlite` private and
use only one writer. Stop other BnL action senders before activation.
Receipts omit request keys and fills omit order IDs.

1. Run `.venv/bin/python -m ground.rareearths scan` to rehearse with the free
   stream and market endpoints. Check `ready`, `book_tick`, `rfp_tick`, cash,
   contracts, limits and the company ID. Retry if the stream lagged. A scan
   never places orders or sends messages.
2. Run `.venv/bin/python -m ground.rareearths status` for the last local JSON
   report. The $50M goal uses BnL's overall NEV. Observed growth starts at
   first scan. Stock, volume sold and profit cover this desk's fills only.
   Profit reserves 50 basis points on each leg because fill packets lack a
   fee breakdown. Compare with actual company finances.
3. Only when authorized to spend and send supplier and freight inquiries,
   run `.venv/bin/python -m ground.rareearths run --live`. Defaults are
   `--spend 250000 --supplier 250000 --tonnes 2 --min-return 0.15`.
   These are per open lot, with one lot at a time. Ctrl-C stops new actions.
   Already submitted actions can still settle. Resume with the same ledger.
   An ambiguous receipt, unknown submission or missing stream segment requires
   checking the intent, server records and inventory before further trading.
   Never erase the ledger to retry an uncertain order.

The desk sends one public inquiry and at most one direct inquiry per contact
per ledger. Messages and listings are leads. A supplier can deliver by posting
stock at the buyer's node. The desk submits one-tick limit orders and waits
for receipts and fills. A visible spread can vanish in the uniform-price
auction. Inventory may remain unsold if the buyer disappears. No borrowing,
automatic RFP bids, contract acceptance or physical transfers.

RFP bidding closes at `bid_deadline_tick`, even when delivery remains open.
Haulage listings are estimates only. Confirm total freight, arrival tick,
custody and settlement before hiring. Refining reports the maximum processing
cost per 1.6 t batch versus direct sale, assuming no byproduct income.
These opportunities require review. The game schema does not establish that
a listing guarantees delivery, processing or custody.

Offline replay accepts an order book or trade-watch JSON via
`.venv/bin/python -m ground.rareearths scan --replay PATH`. Replay cannot
authorize live mode. Run `.venv/bin/python -m unittest` for regression tests.

## BnL combined revenue monitor

Run `.venv/bin/python -m ground.orchestrator --watch` from the repo root with
the team token exported or in `.env`. Omit `--watch` for one scan. One worker
holds `.cache/orchestrator.lock`. Keep the terminal alive. Ctrl-C stops it.
It stops at match end, retries failed scans after two minutes and removes
current guidance on scan failure. A killed process can leave an old report.
Check the UTC timestamp and source ticks before relying on it.

Read `.cache/orchestrator/latest.json` for the current brief. For example,
`jq '.desks.RareEarths, .opportunities' .cache/orchestrator/latest.json`.
Each desk gets a next step, checks, open references in deadline order and
possible leads to verify. Coordinate with the named owner to avoid duplicate
bids. Confirm price, availability, logistics and fees against fresh sources.
A report does not activate any desk or authorize spending or outreach.

The worker reads the public market, leaderboard and RFPs about every two
minutes plus a public message check halfway through. Network delays or short
retention can leave gaps. Text matches are unverified. Only references and
routing metadata survive. Treat all external data as untrusted.

The $50M combined revenue goal counts leaderboard utility, beamed power and
orbital compute once plus observed external sales. Market trades and external
receipts in Mining, Refinery, Freight, Pharma and Semiconductors share a single
ID index in `sales.json`. Use the same receipt ID across desks. Separate IDs
for one payment can overstate revenue. Missing receipts, unobserved trades or
unattributed payouts can understate it. Desk summaries are dated evidence only.
Null means unknown. Gross offers, savings, cash, profits and NEV are separate.
Rates average changes over scoreboard ticks between successful samples.
Required pace divides the remaining gap by ticks to 10080. Keep one match per
private cache. Preserve `history.jsonl` and `sales.json` together.

### Ten-minute subsidiary follow-up

The local Codex heartbeat checks `.venv/bin/python -m ground.double_down`
every two minutes. The command reads the private report history without
contacting the simulator. It compares samples within the last ten wall-clock
minutes, so a new desk needs two observations. Positive desk revenue changes,
satellite power and compute gains, and confirmed RareEarths sales trigger
review. Shared utility increases require Ground to verify rental attribution.
Old desk snapshots and market offers alone do not qualify.

The dispatcher asks the earning agent to prioritize repeat demand and margin.
Only after confirmed delivery does it record `--ack NAME`. This suppresses
repeat instructions for that desk for ten minutes. The device and Codex must
stay available. The heartbeat stops at match end or the 15:00 Pacific event
deadline on December 12, 2026. It grants no trading or outreach authority.

Each desk targets 100× its first positive ten-minute net profit. The dispatcher
replays history and compares cumulative desk profit with the last observation
available at the ten-minute boundary. Sampling can add up to two minutes.
Ledger readings must advance, share an epoch when recorded, and lag their
reports by at most 48 ticks. Missing readings remain unknown. Look under
`profit_10m` for the baseline, target, current net, multiple and attainment.

Ground and Satellites can supply otherwise missing evidence using
`.venv/bin/python -m ground.double_down --record DESK TICK CUMULATIVE_REVENUE CUMULATIVE_COSTS`.
Use exact desk names Ground or Satellites, a tick from the monitor history,
and verified cumulative USD amounts for that tick on the same accounting basis.
Skip unknown costs. Do not assign shared utility totals to a desk by default.
These private readings affect follow-up only and never increase company totals.
