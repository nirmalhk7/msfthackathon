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
