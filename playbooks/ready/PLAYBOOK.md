# Establish what the team can do

Use the [event schedule](https://mntnview-hack.durableintel.com/), [resources](https://mntnview-hack.durableintel.com/resources), [Luma listing](https://luma.com/FrontierSwarms), and any supplied organizer announcements. Record dates, source links and exact unresolved questions. Treat this skill as preparation material and disclose its origin if required.

1. Compare the latest organizer instructions with the published schedule. Confirm team membership, access to Discord, the build window, AI and prior-work rules, sponsor requirements, submission format, and scoring cutoff. If unclear, draft questions for the team lead. Do not post them.
2. Separate documented permissions from unknowns. If prior planning aids are disallowed, exclude this kit from competition use. If prior code is unclear, start competition work from permitted materials during the build window. Keep a record of the starter revision and dependencies.
3. From the checkout, inspect the environment without displaying secrets.

```sh
git rev-parse HEAD
git status --short
python3 --version
command -v curl jq claude
command -v az
command -v docker
git check-ignore -v .env .mcp.json
```

Report missing tools individually. Python 3.11+ is the quickstart baseline. Azure CLI and Docker depend on deployment choice. A missing ignore match for .mcp.json means keep token-bearing configuration outside the checkout. Never print tokens. Tool presence does not establish account access.

4. Assign owners for registration, telemetry, qualification, economics and evidence. Combine roles on smaller teams. One owner handles company enrollment after kickoff. With a preissued token, skip registration. Use the official [quickstart](https://mntnview-hack.durableintel.com/quickstart) to verify company identity, cash, spaceport and current cursor when authorized.

Return a readiness table with item, evidence, owner, next step and blocked activity. Do not enroll, deploy or provision accounts.

**Rehearsal.** Given a preissued token and no ruling on prebuilt software, skip registration, flag reuse as unresolved and restrict preparation to permitted tasks.
