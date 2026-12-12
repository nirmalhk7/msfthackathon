# Recorder

Stores everything the game sends us, raw and lossless, in `data/recorder.sqlite`
(WAL) plus an append-only copy in `data/stream-YYYYMMDD.jsonl`. Read-only: it never
POSTs actions, never calls test-stand, and refuses `/v1/company/telemetry` and
`/v1/company/state` (metered). Token comes from `SPACERACE_TOKEN` / `SPACERACE_API_TOKEN`
(env or `.env`) and is redacted from logs and stored data.

```bash
/opt/homebrew/bin/python3.14 -m venv .venv && .venv/bin/pip install -r requirements.txt
nohup .venv/bin/python -m ingestor.recorder run >> data/recorder.log 2>&1 &   # start
.venv/bin/python -m ingestor.recorder tail -n 20 [--kind action_receipt]       # last packets
.venv/bin/python -m ingestor.recorder stats                                    # counts, gaps, cursor
kill -USR1 $(cat data/recorder.pid)   # force a reconnect
kill $(cat data/recorder.pid)         # stop cleanly
```

What it does: mints a ws-ticket, connects to `/ws/company/stream?after_seq=<cursor>`,
handles `hello` (epoch change, eviction gaps), `stream_lagged` and seq jumps by
backfilling from `GET /v1/company/stream`, reconnects with 0.5/1/2/5 s backoff. Free
public snapshots (health, whoami, leaderboard, market macro/orderbook, rfps, p2p
listings/contracts) every 50 s, `/v1/comms` every 30 s (its window is only 40 s).

Tables (query with `sqlite3 data/recorder.sqlite`):

| table | contents |
|---|---|
| `packets` | one row per stream packet, PK `(stream_epoch, seq)`; `data_json` = packet `data`, `frame_json` = raw frame; `source` = ws/backfill |
| `control_frames` | `hello`, `stream_lagged`, `first_boot`, `epoch_change`, `gap` (info_json has from/to seq), other seq-less frames |
| `snapshots` | `(endpoint, tick, fetched_at, status, data_json)` raw REST bodies |
| `cursor` | single row `(stream_epoch, last_seq)`, updated in the same transaction as packet inserts |
| `v_pulse` | view: cash, debt, weather clearance, assemblies per telemetry_pulse |

Example: `SELECT tick, json_extract(data_json,'$.summary') FROM packets WHERE kind='action_receipt' ORDER BY seq DESC LIMIT 10;`
