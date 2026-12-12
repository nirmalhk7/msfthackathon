# Systems of Intelligence Hackathon

See the [team playbooks and offline rehearsals](PLAYBOOKS.md) for competition preparation, evidence review and judging.

**New to the game?** Start with [how the Space Race environment works](docs/ENVIRONMENT.md): diagrams of their server, our app, every API call, and how an order's result comes back to us. Picking up the work? Read the [handoff](HANDOFF.md) first.

## The Strategist page

**Live page:** https://bnl-swarm.lemonrock-9b39ea15.westus3.azurecontainerapps.io

This is where our agent swarm reports and where the owner answers it. It shows:

- our power income, cash, debt and net value, plus market supply and product margins
- a trend chart, a view (pursue, watch or avoid) and a next step for each of our ten industries
- the Strategist's latest message, the satellite designs it tested, and any launch plan

The charts update by themselves every 5 seconds. After signing in with the owner key, the owner can message the Strategist,
reject a plan, pause new plans or stop a running one.

**Access:** the page opens only from the venue network. Anyone there can read it; the controls need the owner key, which is
never stored in this repository. From anywhere else, run it on your own machine:

```bash
uv venv && uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m swarm feeds      # terminal 1: collects the public market data
SWARM_OWNER_KEY=choose-one .venv/bin/python -m swarm console      # terminal 2: http://127.0.0.1:8080
```

That copy has its own database. It shows live market data and the saved history, but not the live page's messages, and its
buttons do not control the live swarm. How the swarm works, its safety rules and how to deploy it are in
[`swarm/README.md`](swarm/README.md).

## About this repository

A starter repository for teams participating in the [Systems of Intelligence hackathon](https://mntnview-hack.durableintel.com/). Use this template to give your team a shared workspace for collaboration, code, infrastructure, and project documentation.

Select **Use this template** on GitHub to create your team's repository, then invite your teammates as collaborators. GitHub repository access is separate from the Azure access configured below.

For a hands-on synthetic rehearsal, run the [offline practice tools](practice/README.md).

## Table of contents

Follow these procedures in order. The original Azure trial owner completes Procedures 1 and 2; team members then use their assigned Entra accounts for Procedures 3 and 4.

| Procedure | What it covers |
|---|---|
| [1. Sign up for a free Azure account](<Proc1 - Free Azure Trial.md>) | Create the team's Azure trial and record its subscription and tenant IDs. |
| [2. Create team accounts and assign group access](<Proc2 - Invite Teammates.md>) | Run the Bash or PowerShell setup script to register subscription resource providers and create five Entra users, the Azure Admin group, `hack-rg`, and its Owner and SandboxGroup Data Owner assignments. Includes a manual alternative. |
| [3. Recommended Azure services](<Proc3 - Recommended Azure Services.md>) | Choose services, configure service-specific data access, and assign managed-identity permissions. |
| [4. Set up MCP servers for AI agents](<Proc4 - Recommended MCP Server Setup.md>) | Connect Microsoft Learn and Azure MCP servers in supported clients. |

## Included tooling

Run **one** of the equivalent team setup scripts locally or in the optional dev container. Procedure 2 lists the local prerequisites: PowerShell 7.3+ and Azure CLI, or Bash 4+, Azure CLI, `jq`, and `openssl`. On Windows, the Git Bash entry point uses PowerShell for Windows-safe credential storage.

The `.devcontainer\devcontainer.json` configuration provides an optional Linux environment with Azure CLI, Bicep, PowerShell, **Docker-in-Docker**, and an **SSH server** for `gh codespace ssh`. Teams can build and run container images inside the dev container using its own Docker daemon, without sharing the host's Docker socket. Follow Procedure 2 to open it locally or in GitHub Codespaces. Existing containers must be rebuilt to pick up the Docker and SSH features.

Docker-in-Docker requires a **privileged** dev container; use it only on a host that permits this. Local dev containers still require a host container runtime such as Docker Desktop; Codespaces supplies that runtime. See Procedure 3 for building `linux/amd64` images and pushing them to Azure Container Registry when free-trial ACR Tasks are unavailable.

- **Bash:** `scripts\bootstrap-team.sh`
- **PowerShell:** `scripts\bootstrap-team.ps1`

The original trial owner runs the setup script for the team and can rerun the same command to complete missing setup; **no reuse flag is needed**. Each resource is checked before creation: existing valid resources are skipped, and only missing setup is created. Existing users and passwords are preserved, and credential files are written only for new users. Both versions use `scripts\resource-providers.json` to request registration of the required subscription providers, including AKS and its managed-identity, monitoring, and policy support. They skip providers already registered or registering and submit missing registrations **without waiting**. Confirm required providers show **Registered** before deploying services. Participants should not each rerun the script. Node.js/npm and MCP clients are not included; use an IT-approved environment for the MCP setup in Procedure 4.

## Collaborate safely

Keep application code, infrastructure definitions, and shared instructions in your team's repository. Never commit passwords, tokens, Azure credentials, database data, or container image exports. The setup scripts save initial credentials outside the workspace; import them into an approved password manager and distribute only each participant's own credentials. For container runs, import credentials before rebuilding the container.

The `.gitignore` excludes common local state and sensitive files, but it does not replace reviewing changes before committing. After the event, follow the cleanup guidance in Procedures 2 and 3 to remove Azure resources and temporary team identities.
