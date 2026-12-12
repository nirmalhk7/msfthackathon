# Agent swarm

Four Claude agents (Claude Agent SDK) scout, plan, design and test. They share tables in one SQLite database and have no
shell, file, web or game access. Plain code does the arithmetic, decides pass or fail, and is the only thing that can
send game actions. Tommy makes every decision on the owner page. Discord is not used.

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

```bash
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m swarm once      # one full loop, about 3 minutes; no game dollars
SWARM_OWNER_KEY=choose-one .venv/bin/python -m swarm console   # http://127.0.0.1:8080
```

On a laptop with Claude Code signed in, the agents use that sign-in. Anywhere else set `ANTHROPIC_API_KEY`.
`docker compose up --build` runs all roles.

## Rules enforced by code

- A plan runs only with an approval made with the owner key, for that exact action list (digest), within 30 minutes.
- Only a design that passed every check can be proposed. Reports must contain Chinese as well as English.
- `SWARM_LIVE` is off by default: the Executor then previews and sends nothing.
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
- The page has one shared key and no login. Keep ingress internal or behind Entra ID sign-in, and HTTPS only.
- Run only one recorder and one executor per team token.

## Known limits

- The live sequence is tested against a fake game, not the real server.
- The Executor stops if a teammate sends actions at the same moment, because receipts do not say which request they
  answer. Nobody else should send actions while a plan runs; a stop after launch can leave a satellite without its
  control software.
- One launcher (the starter rocket) and the six parts the orbit simulator models. Results are estimates.
