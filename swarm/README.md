# Agent swarm

Four Claude agents (Claude Agent SDK) scout, plan, design and test. They share tables in one SQLite database and have no
shell, file, web or game access. Plain code does the arithmetic, decides pass or fail, and is the only thing that can
send game actions. The owner steers it from the Strategist page, described in the
[main README](../README.md#the-strategist-page).

The Scout reports on ten industries every round: rockets, satellites, gas, pharma, ground rental, telecom, space
logistics, semiconductor, refinery and rare earth (asteroid mining). `swarm/industries.py` works out the figures from free
public data. The Strategist gives each one a stance (pursue, watch or avoid) and a next step, and answers what the owner
writes on the page. Only satellites can go on to design and launch; the rest is advice.

```
feeds ──► Scout ──► Strategist ──► Designer ◄──► Tester ──► Strategist ──► owner page ──► Executor
(code)   findings    goal+budget    designs      both sims    proposal      approve       (code)
```

| Role | Kind | Writes | Secrets it needs |
|---|---|---|---|
| `ground.ingest` | code | live stream | `SPACERACE_API_TOKEN` |
| `swarm feeds` | code | free public data | none |
| `swarm scout` / `strategist` / `designer` / `tester` | Claude | findings / goals, reports, proposals / designs / test results | `ANTHROPIC_API_KEY` |
| `swarm console` | code | decisions and notes | `SWARM_OWNER_KEY` |
| `swarm executor` | code | game actions | `SPACERACE_API_TOKEN` |

## Run it

For the local dashboard, follow the [console walkthrough](../README.md#the-strategist-page).
To collect fresh public market data while the game server is available, run
`.venv/bin/python -m swarm feeds` in a second terminal. Set a private `SWARM_OWNER_KEY`
before starting the console if you need owner controls. Keep the console on localhost.

The following agent loop requires Claude access and can incur model charges.

```bash
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m swarm once      # one full loop, about 3 minutes; no game dollars
.venv/bin/python -m swarm console   # http://127.0.0.1:8080
```

On a laptop with Claude Code signed in, the agents use that sign-in. Anywhere else set `ANTHROPIC_API_KEY`.
`docker compose up --build` runs all roles.

## The page's data

Every trend gets a new point every 5 seconds. What changes that often differs:

| What | New value |
|---|---|
| Our cash, debt and power income; power and computing prices; market supply | every 5 seconds |
| Everything else, including net value | every 30 seconds |

The open page refreshes its charts every 5 seconds from `/live`. The charts grow for as long as the swarm runs. A new
deployment or restart empties the database; the charts then start again from `swarm/history.json`, a saved export, so any
points after that export are lost. Medicine, chip and refined metal prices in the export are worked out from their sector
price, which they follow in a fixed ratio.

## Rules enforced by code

- A plan runs only with the owner's approval for that exact action list (digest), within 30 minutes. The approval is a
  click on the page, or the standing approval below.
- Only a design that passed every check can be proposed. The Scout and Strategist must cover all ten industries.
- `SWARM_LIVE` is off by default: the Executor then previews and sends nothing.
- `SWARM_AUTO_APPROVE=1` is the owner's standing approval: the Executor runs a plan that passed every test without a
  click. All other checks still apply, the plan must fit our cash, the owner has `SWARM_VETO_S` (120) seconds to reject,
  and the page has buttons to pause new plans or stop a running one.
- Caps: `SWARM_MAX_PLAN_USD` and `SWARM_TOTAL_CAP_USD` in game dollars (default 500,000 each);
  `SWARM_TURN_BUDGET_USD` (0.75) and `SWARM_DAILY_BUDGET_USD` (20) in real Claude dollars.
- Other teams' listings reach only the Scout, marked as untrusted.

## Deploying to Azure

- Run all roles as containers of **one** Container App with exactly **one replica**, sharing one `EmptyDir` volume at
  `/data`. SQLite in WAL mode needs a local disk shared by one host: do not put it on Azure Files, and do not scale out.
  `EmptyDir` is wiped when the replica is replaced; moving to PostgreSQL means replacing `swarm/blackboard.py` and
  `ground/store.py`.
- Put the four secrets in Key Vault and give each container only the ones in the table above.
- The container argument is the role, for example `["swarm", "scout"]` or `["ground.ingest"]`.
- The owner signs in with one shared key; anyone who can open the page can read it. Keep ingress internal or behind Entra ID sign-in, and HTTPS only.
- Run only one recorder and one executor per team token.

## Known limits

- The live sequence is tested against a fake game, not the real server.
- The Executor stops if a teammate sends actions at the same moment, because receipts do not say which request they
  answer. Nobody else should send actions while a plan runs; a stop after launch can leave a satellite without its
  control software.
- One launcher (the starter rocket) and the six parts the orbit simulator models. Results are estimates.
