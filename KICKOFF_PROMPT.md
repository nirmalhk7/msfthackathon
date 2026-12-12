# Paste this into Claude Code as your first message

Read CLAUDE.md and docs/CONTEXT.md. Then:

1. The `spacerace` MCP server is configured in .mcp.json. Use it to call read_docs, get_catalog and get_company_whoami. Summarize
   our home spaceport, azimuth corridor, cash, and anything in the live docs that
   contradicts docs/CONTEXT.md (update CONTEXT.md where it does).
2. Propose the repo layout from CLAUDE.md (Python 3.11, uv, SQLite) and scaffold it.
3. Build the ingestor first: ws-ticket → WebSocket → SQLite keyed by
   (stream_epoch, seq), with gap backfill from /v1/company/stream and reconnect.
   Include a tiny CLI that tails the latest telemetry_pulse and action_receipt.
4. Then build the local 0.5 s RK4 ascent twin + a step(telem, mem) flight program
   that reaches leo_return and passes a local VM-subset linter (no try/except,
   lambda, class, with, `is`; ≤ 24,576 bytes).
Stop and show me before spending any game money (test stand, fuel, launch).
