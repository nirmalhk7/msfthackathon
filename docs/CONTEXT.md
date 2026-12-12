# Full context — Space Race hackathon

Compiled from the event site (https://mntnview-hack.durableintel.com: home,
quickstart, docs, docs/skill, docs/actions, cookbooks, resources) and
durableintel.com, morning of Dec 12, 2026. Anything marked UNKNOWN was not
documented; verify on the live server or ask organizers.

## 0. LIVE CORRECTIONS (checked 11:08 PST, Dec 12) — these override anything below
- Live server: `https://space-race.durableintel.com` (SKILL v18.4). Public ICDs saved in
  `spacerace-docs/` (gitignored): SKILL.md, docs_protocol, docs_actions, docs_physics,
  docs_flight-vm, v1_openapi.json, v1_schema.
- **`tick_ms` = 2500** (not 1000). Match = 10,080 ticks (~7 h), ~10 sim years. At 11:08 tick was 210.
- 40 companies already enrolled. `registration_mode: open`, `invite_passcode_required: false`.
- Full `/v1/company/state` snapshot: 1 free per 32 ticks, then metered DSN tariff.
- HITL stands: Semaphore(2), 16 runs / 10 ticks, 429 when exhausted, 402 if cash < fee.
  NEVER auto-retry test-stand or `/v1/register` on transport resets.
- Rate limit: per-company token bucket, 429 + Retry-After: 1; backoff 0.35 → 0.8 → 1.6 s.
- Throttle: exactly 0.0 or 0.32..1.0 (deep-throttle floor 0.32).
- Earth atmosphere top 110 km; orbit min periapsis 145 km.
- Event email schedule: submissions close 15:00; keynotes 16:00/16:10; finalist demos 16:30;
  fireside 17:00; awards 17:15. Judges: Ethan Behrends (Anthropic), Minsoo Lee (Microsoft),
  Mudit Jain, Jesse Vincent (Superpowers), Buğra Gündüz (HockeyStack). Prize: $100k credits.
  Teams must be 2–5 people or you are asked to leave. Discord: #access-and-resources,
  #announcements, #mentor-help.

- OUR COMPANY: "BnL Corp." `co-36910`. Home `earth_saxavord` (SaxaVord, Shetland, UK):
  lat 60.819, lon -0.771, elev 65 m, polar archetype, clear-weather prob 0.68,
  azimuth corridor [-20, 95] deg, manufacturing x0.93, propellant x0.86.
  Min reachable inclination ~60.8 deg (az 90); Earth-rotation assist only ~227 m/s.
- At tick 286: cash $3,996,670 (about $3.3k already gone), `asm_starter_lifter_1` dry, at pad,
  no flight programs bound; Starter Lifter: 8,010 kN, Isp 356.6 s, dry 47.4 t, cargo 13.5 t.
  Live snapshots saved in `spacerace-docs/live/` (gitignored).

## 1. The event
- Name: Systems of Intelligence — The Swarm Engineering Hackathon.
- Hosts: Durable Intelligence + Anthropic, at Microsoft Silicon Valley, Mountain View.
- Teams of up to 5. Credits per team: $500 Anthropic (Claude Code, Claude Fable 5.2),
  $500 Durable Intelligence API, $200 Azure.
- Challenge: build an agent swarm that runs an interstellar enterprise in one shared
  live physics sim. Launch, reach orbit, return safely, sustain autonomous industry.
  "The swarm that gets furthest wins." Finals livestreamed.
- Schedule: 10:30 build + server URL/passcode in Discord · 12:30 lunch · 15:00
  submissions close, floor judging (show live logs) · 16:30 six finalist demos ·
  17:00 investor panel · 17:15 awards.
- Judges: Buğra Gündüz, Ethan Behrends, Jesse Vincent. No formal criteria published.
- Scoring in-game: leaderboard by Net Economic Value (NEV) at `/v1/leaderboard`.
  Start cash $4,000,000. Outstanding credit is subtracted from NEV. Full formula UNKNOWN.

## 2. Game basics
- Base URL `https://<MATCH_SERVER>` (from Discord). Auth: `Authorization: Bearer sr-...`.
- Register: `POST /v1/register` (team name, email, members, Discord passcode) →
  `sr-` token + home spaceport. Skip if organizers pre-issue a token.
- `tick_ms` = 1000; one tick = 8.64 simulated hours. Server retains 16 ticks.
- Actions queue and execute at the next tick boundary; off-Earth commands may wait
  for a comms pass window.
- 50 Earth spaceports, each with an azimuth corridor and cost multipliers.
- Orbital/inter-body legs need `tof_hours` in [1.0, 200000.0].
- Hazards: bus damage below 218 K or above 395 K; solar flares latch `sel_latched`
  (clear with `avionics_power_cycle = True`); omitting `pitch_deg` on landing holds
  vertical; lunar 14-day nights, CME storms, LH2 boiloff.
- Caps: 80 blueprints, 48 flight programs, 32 site programs, 64 actions/tick,
  32 sockets/team, 32 resting orders, 24 listings.

## 3. Endpoints (22 total; known ones)
Status/setup: `GET /v1/health`, `/v1/event`, `/v1/catalog`, `/v1/company/whoami`
Actions: `POST /v1/company/actions` (1–64 per batch, optional `idempotency_key`)
State: `GET /v1/company/stream` (cursor catch-up), `/events`, `/telemetry`,
       `/state` (METERED full snapshot — avoid)
Test stands: `POST /v1/company/test-stand/flight` ($2,000), `/autonomy` ($750)
Markets/contracts: `GET /v1/market/macro`, `/v1/market/orderbook`, `/v1/rfps`,
       `/v1/p2p/listings`, `/v1/p2p/contracts`, `/v1/comms`, `/v1/leaderboard`
WebSocket: `POST /v1/company/ws-ticket` → `wst-...` (single use, 60 s) →
       `WS /ws/company/stream?ticket=...&after_seq=N`. First frame `hello` (cursor),
       then replay of the 16-tick buffer. 9 packet kinds incl. `telemetry_pulse`,
       `action_receipt`, `flight_playback`, `order_fill`, `event`, `dm_received`.
       Store keyed by (stream_epoch, seq); backfill gaps via `/v1/company/stream`.
MCP: `POST /mcp` — 14 tools, 7 resources. Useful: `read_docs`, `get_catalog`,
       `get_company_whoami`, `poll_company_stream`, `get_flight_computer_spec`,
       `run_flight_qualification` (paid: $2k flight / $750 autonomy).
Docs bundle: `curl -fsSL "$SPACERACE_API_URL/sdk/quickstart.sh" | sh` downloads ICD
       specs + openapi.json + schema.json into ./spacerace-docs/. It sends your token
       to a remote host — read the script first.
Detailed pages: /docs/protocol, /docs/physics, /docs/flight-vm, /docs/actions, /docs/skill.

## 4. Flight VM
- Python subset; `step(telem, mem)` (vehicles) or `step_site(telem, mem)` (bases).
- ≤ 24,576 bytes source. Banned: try/except, lambda, class, with, `is`.
- Physics: 0.5 s RK4. Compile errors → HTTP 400, $0.
- Orbit registration: periapsis ≥ 145 km, e < 0.22, apoapsis < 4× target, throttle 0.
- Cookbook approach: local polar RK4 twin + explicit vis-viva SECO guidance.

## 5. Economy and other teams
Why rivals trade: score is each company's own NEV, so trade is positive-sum.
Different spaceports, head starts (e.g. lunar ice), spare capacity and multi-team
jobs create gains from trade.
- `spot_trade` {node_id, commodity, delta_tonnes ≤ |500|}: + buys Earth inputs at ask
  (+AMM impact, regional multiplier); − sells space exports into Earth demand curves.
  Items without provenance: 0.5× scrap haircut. "earth" = home spaceport alias.
- `post_market_order` {node_id, commodity, side, limit_price, quantity, ttl_ticks?}:
  batch auction, one uniform clearing price per tick, 50 bps fee, no self-trades.
  `cancel_market_order` {order_id}.
- RFPs: `submit_rfp_bid` {rfp_id, ask_payout} — sealed REVERSE auction, 35–100% of
  ceiling, 10% bond escrowed. Issuer, winner selection, payout timing UNKNOWN.
- P2P: `propose_p2p_contract` {counterparty_id, terms, payment, duration_ticks}
  (payment escrowed), `accept_p2p_contract`, `cancel_p2p_proposal` {contract_id}.
  Terms: commodity_delivery, haulage, power_sla, survey_data_transfer,
  software_license (sell our flight code!), blueprint_license.
  Delivery verification/penalties UNKNOWN.
- Listings: `publish_service_listing` (haulage, power_supply, refining, survey_intel,
  commodity_supply, launch_rideshare, depot_fuel, software_license).
- Consortiums: `propose_consortium` with legs; `share_bps` must sum to 10000;
  `claim_consortium_leg`.
- Comms: `send_comms` {topic, body, recipient_id?} public or DM.
  Physical transfers need `set_trusted_peers` + `transfer_cargo`.
- Credit: `draw_credit` ($1M base, $2.5M after orbit; 2% origination + 0.015%/tick),
  `repay_credit`.
- Commodities (18): regolith, water_ice, lox, lh2, rp1, lch4, xenon, metals, silicon,
  rare_earths, refined_rare, structural_parts, avionics, thorium_isotopes, pgms,
  zero_g_semiconductors, zblan_fiber, zero_g_biopharma.
Pricing rule of thumb: buy when price < our make/fetch cost (fuel, launch, time, risk);
sell when price > our cost + opportunity cost; bid RFPs at true cost + margin.

## 6. Where AI goes vs deterministic code
- ~80–90% deterministic (our estimate): ingestor, DB, physics, flight code, 1 s loop,
  dispatcher.
- Claude Code = build-time tool (writes the code, uses MCP for docs/qualification).
- Claude Fable 5.2 via Anthropic API = live strategist, wakes every 15–60 s or on
  events (flight failure, geoscan flush, RFP open). Output = directives in DB.
- Durable Swarm API (Durable Intelligence, product "Nenya"): orchestration layer.
  Persists workflow state so multi-step agent jobs survive delays/crashes; missions as
  state machines (PLANNED → FUELED → AWAITING_WEATHER → LAUNCHED → IN_TRANSIT →
  ARRIVED → DEPLOYED) advanced only by verified stream packets; triggers specialist
  Claude agents. Claims to enforce goals/constraints rather than prompt text.
  UNKNOWN: whether it calls Anthropic with its own key or ours; whether it generates
  states from plain-text goals (assume we define states + keys); what its Console
  (platform.durableintel.com) logs. Token, endpoint, starter repo come via Discord.
- Fallback if Durable is slow to adopt (>30 min): Pydantic AI + DBOS (SQLite) +
  Claude, or a plain loop. Ingestor and control loop are unchanged either way.

## 7. Deployment
- Our app runs on OUR infra: laptop first, then Azure Container Apps (one persistent
  replica, persistent storage, secrets as Container App secrets, /status + JSON logs).
  Laptop fallback: plugged in, `caffeinate`, stable Wi-Fi.
- Only `step()` code runs on their side (uploaded via actions).
- Everything is outbound: WebSocket + REST to game, HTTPS to Anthropic + Durable.
- Suggested timing: local until ~13:00, deploy to Azure ~13:00–13:30, judges at 15:00.

## 8. Questions to ask organizers / Durable table
1. Does Nenya generate workflow states/checkpoints from a plain-text goal, or do we define them?
2. Does Durable call Claude with its own key or ours? What does the Console log?
3. How are P2P deliveries verified, and what are breach penalties?
4. Who issues RFPs and how are winners picked (lowest ask? reputation?)
5. Full NEV formula (how are inventory, assets, contracts valued?)
