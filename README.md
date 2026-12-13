# BnL Mission Control

A Python system for running a simulated space company. Our team built it for the Systems of Intelligence hackathon, where a launch could succeed and still lose money.

[Watch the demo](demo-film/BnL.mp4) · [Explore the architecture](swarm/README.md) · [Read the flight reports](docs/README.md)

On our second mission, a rocket carried **9.8 tonnes** to a 165 × 201 km orbit. The satellite earned **$15,522 in simulated revenue** over 31 ticks. Debris destroyed it before it could recover the cost of launch. The mission [lost about $395,000](docs/INCIDENT-second-orbit.md). That gap between flight success and financial success is why the project includes both a physics simulator and a budget check.

## Dashboard at tick 9,989

By this late-match snapshot, BnL had recorded **$2,628,473 in simulated power income** and **$53,513 in service income**. The balance sheet showed **$48,148 in cash**, **$2,746,674 in debt**, and **−$2,377,238 in net economic value**.

![Strategist dashboard showing the approval queue, power income, cash, debt, net economic value, and market supply](docs/strategist-finances.png)

The Strategist recommended keeping ground rentals and telecom offers listed. Across ten industries, it marked two **Pursue**, six **Watch**, and two **Avoid**.

![Strategist industry cards showing Ground Rental and Telecom marked Pursue and Rockets and Gas marked Watch](docs/strategist-industries.png)

## Reproduce a flight offline

From the repository root, run this with Python 3.11 or newer. It uses the standard library and recorded game data. No credentials, cloud services or model calls are needed.

```sh
python3 physics/exact_sim.py --verify
```

The [ascent simulator](physics/exact_sim.py) advances the vehicle in half-second steps using fourth-order Runge–Kutta integration. It replays three test-stand runs and one in-game launch. Look for `run 4 LIVE OK` and matching **165.0 × 180.2 km** orbits. “LIVE” identifies the recording. The command runs locally.

The model stops at orbital insertion. The [first flight report](docs/INCIDENT-first-orbit.md) explains what happened next when cooling exhausted the battery.

## How a proposal becomes a mission

```mermaid
flowchart LR
    A[Market feeds] --> B[Scout]
    B --> C[Strategist]
    C --> D[Designer]
    D <--> E[Tester]
    E --> F[Owner review]
    F --> G[Python executor]
    G --> H[Game API]
    H --> I[Stream recorder]
    I --> J[(SQLite)]
    J --> B
```

Four Claude agents assess ten industries. Only satellite proposals can progress to launch in this workflow. Agents write to shared SQLite tables. The executor holds the game credentials and defaults to preview mode.

| Engineering question | Where to look |
| --- | --- |
| What if a plan changes after approval? | The [executor](swarm/executor.py) checks the approved digest, plan age and spending limits again. [Tests](tests/test_swarm.py) exercise stale and altered plans. |
| What if the connection drops after submission? | The [recorder](ground/ingest.py) stores stream packets. The [mission daemon](ground/daemon.py) checks receipts and halts on ambiguous outcomes. |
| How do we distinguish income from profit? | The [accounting logic](ground/double_down.py) compares cumulative profit across time windows. [Desk tests](tests/desks/test_double_down.py) cover the baseline calculation. |

## Run the tests

With [uv](https://docs.astral.sh/uv/) installed, create a local environment and run the suite from the repository root.

```sh
uv venv --python 3.13
uv pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

The [core tests](tests/) cover orbital mechanics, ground control and the swarm. The [desk tests](tests/desks/) cover individual industries and cross-desk accounting. For a smaller offline exercise, try the [stream replay drill](practice/README.md).

## The Strategist page

The hackathon deployment has been retired. After installing the dependencies above, start the [console](swarm/console.py) locally to explore the ten industry panels and mission review interface.

```sh
.venv/bin/python -m swarm console
```

Open http://127.0.0.1:8080 and stop the server with Ctrl+C. The console alone starts no agents. On a clean checkout the charts start empty and owner controls are disabled. The [swarm guide](swarm/README.md) explains how the feed process loads saved history and collects fresh data when the game server is available. Model calls and cloud deployments can incur charges.

## Repository guide

- [Swarm](swarm/) coordinates agents, decisions and execution. [Ground](ground/README.md) contains telemetry, mission control and the industry desks.
- [Physics](physics/) models ascent and orbital budgets. [Flight](flight/) holds the onboard programs for the simulation.
- [Documentation](docs/README.md) indexes the mission reports, earlier prototypes, competition notes and archived setup guides.
- [Team playbooks](PLAYBOOKS.md) describe the rehearsals. [Demo film](demo-film/) contains the presentation and its source files.
