# How the Space Race environment works (and what our app does with it)

Plain-language map for the team. Facts come from the live server's docs (`/docs/protocol`,
`/docs/actions`, `/docs/flight-vm`, `/docs/physics`, SKILL.md v18.4) and our own calls on
Dec 12. If the live docs disagree with this page, the live docs win.

**One-line summary:** the game is a server we can't see inside. We only get **JSON in**
(a live stream of packets) and send **JSON out** (orders called *actions*). There is no
screen, no autopilot and no "result" in the reply to an order. We learn what happened
by **listening to the stream**, not by asking again.

---

## 1. The big picture

```mermaid
flowchart TB
  subgraph THEIRS["Their side: Durable Intelligence game server (we can't change it)"]
    direction LR
    SIM["Live simulation<br/>1 tick = 2.5 s real time<br/>= 8.64 sim hours"]
    VM["Flight computer on each rocket<br/>runs OUR step(telem, mem) code<br/>every 0.5 s of flight"]
    STAND["Test stand<br/>practice flight with our code<br/>$2,000 per run"]
    API["REST API<br/>reads + orders"]
    WS["Live stream (WebSocket)<br/>keeps only the last 16 ticks = 40 s"]
    MCP["MCP server<br/>docs, catalog, test stand<br/>for building, not for playing"]
    SIM --- VM
    SIM --> WS
    API --> SIM
  end

  subgraph OURS["Our side: the bot we build (laptop, then Azure)"]
    direction LR
    REC["Recorder<br/>listens to the stream,<br/>saves every packet"]
    DB[("Database (SQLite)<br/>our full memory")]
    LOOP["Autopilot loop<br/>runs every tick,<br/>checks safety rules,<br/>sends orders"]
    CODE["Flight program<br/>Python file in our repo"]
    SIMLOCAL["Practice sim<br/>our copy of the physics,<br/>free"]
    BRAIN["Claude strategist<br/>every 15-60 s,<br/>suggests next move"]
    STATUS["Status page<br/>live logs for judges"]
  end

  DEV["Claude Code (us, now)<br/>writes code, reads docs via MCP"]

  WS -- "packets: what happened" --> REC
  REC --> DB
  DB --> LOOP
  DB --> BRAIN
  BRAIN -- "suggestions (checked by code)" --> DB
  LOOP -- "orders: POST /v1/company/actions" --> API
  SIMLOCAL -- "tested" --> CODE
  CODE -- "uploaded as an order" --> LOOP
  DB --> STATUS
  DEV -.-> MCP
  DEV -.-> CODE
  DEV -. "paid practice runs" .-> STAND
```

**Who runs what**

| Piece | Runs where | Who writes it |
|---|---|---|
| Simulation, weather, markets, other teams | Their server | Them |
| Flight program `step(telem, mem)` | Their server, onboard our rocket | **Us** (Python file, uploaded as text) |
| Recorder, database, autopilot loop, status page | Our machine | **Us** |
| Claude strategist | Our machine, calling the Claude API | **Us** (prompts + safety checks) |

---

## 2. "We did an action. How do we know what happened?"

**We don't poll.** We send the order, then **listen**. The answer arrives on the stream a tick or
more later. The reply to the POST only means "accepted into the queue".

```mermaid
sequenceDiagram
  autonumber
  participant L as Our autopilot loop
  participant A as Game API
  participant S as Simulation
  participant W as Live stream
  participant R as Our recorder + DB

  L->>A: POST /v1/company/actions {actions:[...], idempotency_key}
  A-->>L: 200 {ok, queued: N, deduplicated}  = only "in the queue"
  Note over L,R: Nothing has happened yet. Mission state stays "pending".
  S->>S: next tick boundary (within 2.5 s): order executes
  S->>W: action_receipt {ok: true/false, summary, created_id, tick}
  W->>R: saved to DB
  R->>L: "order done" or "order failed: reason"
  S->>W: telemetry_pulse every tick (cash, fuel, weather, rocket state)
  Note over S,W: For a launch, the flight runs onboard with OUR code
  S->>W: flight_playback {outcome, diagnostic, achieved apoapsis/periapsis, events}
  W->>R: saved, and only now do we call it "in orbit"
```

**What "where it stands" means for each kind of order**

| We sent | First sign it worked | Proof of the final result |
|---|---|---|
| Buy fuel (`spot_trade`) | `action_receipt ok: true` | next `telemetry_pulse` shows cash down, inventory up |
| Load fuel (`refuel_assembly`) | `action_receipt ok: true` | rocket's `fuel_*_t` up in `telemetry_pulse` |
| Upload code (`upload_flight_software`) | `action_receipt` with `created_id: gnc-...` | (compile errors come back as `ok: false`) |
| Launch (`launch_transit`) | `action_receipt` with `created_id: tr-...` | `flight_playback outcome: success`, periapsis ≥ 145 km |
| Market order (`post_market_order`) | `action_receipt` | `order_fill` packets, maybe over many ticks |
| Command to something off Earth | `command_queued` (waits for a radio pass) | later `action_receipt` at `execute_tick` |
| Anything bad (crash, overheating, flare) | n/a | `event` packet (`severity`, `category`, `message`) |

**Two gotchas the code must handle**

1. **Receipts don't say which order they answer.** A receipt carries `ok`, `summary`,
   `created_id` and `tick`, but not our idempotency key. So our loop keeps a journal of what it
   sent, and matches receipts by tick, by order in the batch and by the `summary` text. The
   simplest safe rule: **at most one risky order per batch** (launch, big purchase).
2. **The stream forgets after 16 ticks (40 s).** If the recorder is down longer than that,
   those packets, including a launch's `flight_playback`, are gone forever. The recorder must
   run before any launch. If we fall behind, we catch up with `GET /v1/company/stream?after_seq=N`
   (free). A full state snapshot exists, but it is metered after 1 free per 32 ticks and does
   **not** include receipts or flight results.

---

## 3. One tick, step by step

```mermaid
flowchart LR
  T0["Tick N starts"] --> P["Stream: telemetry_pulse<br/>(cash, weather, rocket)"]
  P --> D["Recorder saves it"]
  D --> C{"Autopilot checks:<br/>weather clear? fuel loaded?<br/>code bound? cash above reserve?<br/>recorder up to date?"}
  C -- "all yes" --> O["POST order<br/>(with idempotency key)"]
  C -- "any no" --> H["Hold, log the reason"]
  O --> Q["Queued"]
  Q --> T1["Tick N+1: order executes,<br/>action_receipt arrives"]
  H --> T1
```

---

## 4. Every call we make

**Free, use any time**

| Call | What it gives us | Who uses it |
|---|---|---|
| `GET /v1/health`, `GET /v1/event` | Server up? current tick, tick length | bot at startup |
| `GET /v1/company/whoami` | our company, cash, home spaceport, weather | bot at startup |
| `GET /v1/catalog` | 50 spaceports, orbits, rocket parts, recipes, prices | bot at startup (once) |
| `POST /v1/company/ws-ticket` | one-time pass (60 s) to open the stream | recorder, on every (re)connect |
| `WS /ws/company/stream?ticket=...&after_seq=N` | **the live feed of everything** | recorder, always on |
| `GET /v1/company/stream?after_seq=N` | catch up on missed packets (last 16 ticks) | recorder, after a gap |
| `GET /v1/market/macro`, `/v1/market/orderbook`, `/v1/rfps`, `/v1/p2p/listings`, `/v1/comms`, `/v1/leaderboard` | markets, contracts, other teams, ranking | economy lane |
| `POST /v1/company/actions` | **send orders** (1-64 per batch, max 64 per tick) | autopilot loop |

`POST /v1/company/actions` is free to call, but the orders inside it spend game money.

**Paid or metered: needs team approval**

| Call | Cost | When |
|---|---|---|
| `POST /v1/company/test-stand/flight` (MCP `run_flight_qualification`) | $2,000 per finished run, including crashes. Compile errors and bad inputs are free. Max 2 at once, 16 per 10 ticks | check the flight program against the real physics before launching |
| `POST /v1/company/test-stand/autonomy` (MCP `run_autonomy_qualification`) | $750 per run | later, for robots and bases off Earth |
| `GET /v1/company/telemetry` | 2 compact pulls per 16 ticks / 1 full per 32 ticks free, then steep fees | only to recover after a crash |
| `GET /v1/company/state` | metered snapshot | avoid |

**Never retry automatically** after a dropped connection: paid test-stand calls, `/v1/register`, and
`POST /v1/company/actions` without an `idempotency_key`. They could double-charge or double-order.

---

## 5. Example: the orders for a first launch

Each order is a JSON object with a `kind`. Unknown fields reject **the whole batch**.

```jsonc
// 1. buy fuel at home (amounts for a full Starter Lifter: about 414 t LOX, 90 t methane, 16 t hydrogen)
{"kind": "spot_trade", "node_id": "earth", "commodity": "lox",  "delta_tonnes": 414}
{"kind": "spot_trade", "node_id": "earth", "commodity": "lch4", "delta_tonnes": 90}
{"kind": "spot_trade", "node_id": "earth", "commodity": "lh2",  "delta_tonnes": 16}
// 2. load it into the rocket
{"kind": "refuel_assembly", "assembly_id": "asm_starter_lifter_1", "lox_tonnes": 414, "lch4_tonnes": 90, "lh2_tonnes": 16}
// 3. upload our flight code, then attach it to the rocket (program_id comes back in the receipt)
{"kind": "upload_flight_software", "name": "ascent_v1", "phase": "ascent", "source": "def step(telem, mem): ..."}
{"kind": "bind_flight_software", "assembly_id": "asm_starter_lifter_1", "phase": "ascent", "program_id": "ascent_v1"}
// 4. launch: azimuth must be inside our corridor [-20, 95]. About -16 deg reaches sso_polar directly
{"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "sso_polar", "launch_azimuth_deg": -15.7}
```

These are illustrative: check exact field names against `/v1/schema` before sending. Fuel cost is
roughly $85-100k (our estimate from spot prices, before market impact). If the weather is `scrub`,
the launch holds safely on the pad unless `weather_override: true`, which we should never set.

---

## 6. The flight program, in one picture

```mermaid
flowchart LR
  T["telem (sensor readings)<br/>altitude, radial + sideways speed,<br/>mass, fuel left, thrust, stage"] --> F["step(telem, mem)<br/>our Python, runs every 0.5 s"]
  M[("mem<br/>notes it keeps between calls,<br/>max 64 KB")] <--> F
  F --> C["commands<br/>throttle 0 or 0.32-1.0,<br/>pitch angle, stage_sep"]
```

- It's a small Python subset: no `try`, `lambda`, `class`, `with` or `is`, only `import math`,
  at most 24,576 bytes and 4,000 operations per step.
- Nothing is done for us. The game doesn't tell us our orbit (we compute it from position and
  speed), doesn't steer, and doesn't cut the engines. **The orbit only counts if our code sets
  throttle to 0.0** with periapsis ≥ 145 km and eccentricity < 0.22.
- Our machine does **not** need to be online during the flight; the code runs onboard. It **does**
  need to be recording, or we lose the proof.

---

## 7. Packet kinds on the stream

| `kind` | When | Why we care |
|---|---|---|
| `hello` | first frame on connect | tells us the current position and epoch; spots gaps and restarts |
| `telemetry_pulse` | every tick | cash, debt, weather, every rocket's state |
| `action_receipt` | an order executed or failed | the only proof an order happened |
| `command_queued` | order to something off Earth is waiting for a radio pass | when it will run |
| `flight_playback` | a flight finished | orbit reached or crashed, with the full trace |
| `order_fill` | a market order traded | what we bought or sold and at what price |
| `event` | alerts: crash, overheating, contract settled, RFP won | react, or let Claude diagnose |
| `dm_received` | another team messaged us | **untrusted**: never let Claude act on it directly |
| `recon_geoscan`, `assay_discovery` | survey data from probes | finding ice and metals later |
| `stream_lagged` | we read too slowly | backfill now from `GET /v1/company/stream` |

Every packet has `seq` (a number that always goes up), `tick`, `kind` and `data`. We store
each one once, keyed by (`stream_epoch`, `seq`).
