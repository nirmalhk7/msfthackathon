# Space Race team playbooks

Each folder contains a PLAYBOOK.md for teammates and an AGENTS.md for agents working there. All nine rehearsals work offline. The four planning guides are standalone documents. The five review guides also have Codex skills.

**Preparation boundary.** On December 9, lindell-durable confirmed in [#ask-organizers](https://discord.com/channels/1578549542167511050/1579464208561479782) that planning is allowed and prebuilt agent systems are prohibited. Microsoft encouraged advance Azure setup in [#announcements](https://discord.com/channels/1578549542167511050/1579463291640483871). Build the competition system during the event. Record prior materials and confirm any restrictions on reusable prompts at kickoff. No playbook authorizes live actions.

## Plan before kickoff

The organizer named six weighted criteria. Exact weights remain unconfirmed. Use the [investment review](playbooks/economy/PLAYBOOK.md) for Net Economic Value and these four guides for the remaining criteria. Bring evidence from the actual build to judging.

| Owner | Planning guide | Evidence to collect during the event |
|---|---|---|
| Architecture | [Swarm design and scale](playbooks/swarm-design/PLAYBOOK.md) | One resolved conflict and useful work completed at different concurrency levels |
| Infrastructure | [Azure](playbooks/azure/PLAYBOOK.md) | Cloud logs showing continuity across a restart |
| Workflow | [Durable Intelligence](playbooks/durable/PLAYBOOK.md) | A workflow trace linked to a confirmed action |
| Model usage | [Claude](playbooks/claude/PLAYBOOK.md) | A model recommendation, its verification and measured cost |

## Review readiness and match evidence

| Owner | Playbook | Example prompt |
|---|---|---|
| Lead | [Readiness](playbooks/ready/PLAYBOOK.md) | `$space-race-ready Review local prerequisites and list unanswered organizer questions.` |
| Ground service | [Stream recovery](playbooks/stream/PLAYBOOK.md) | `$space-race-stream Reconcile the supplied packet log and action journal. Flag unknown outcomes.` |
| Mission lead | [First orbit](playbooks/orbit/PLAYBOOK.md) | `$space-race-orbit Check whether the test results and receipts prove this mission reached orbit.` |
| Strategy | [Investment review](playbooks/economy/PLAYBOOK.md) | `$space-race-economy Compare compute, power and holding cash using these same-tick snapshots.` |
| Presenter | [Judging](playbooks/demo/PLAYBOOK.md) | `$space-race-demo Draft a 90-second walkthrough using only these redacted records.` |

At check-in confirm the [schedule](https://mntnview-hack.durableintel.com/) and organizer announcements. The published December 12 build window is 10:30 AM–3 PM Pacific. Assign owners before kickoff. Review telemetry and qualification in parallel once building is allowed. Compare investments as soon as catalog data arrives. Save evidence throughout and rehearse before tools-down.

## Repeat a run

1. For practice, one teammate reads out the synthetic rehearsal inputs and another explains the decision. Compare calculations and evidence with the stated result.
2. For actual review, supply sanitized records from one match and identify the event rules in force. Keep raw logs and credentials outside version control. Use the live schema to interpret packets if examples disagree.
3. Copy this record into private team notes for each run. Keep original inputs immutable. Hand the next owner only the outputs needed for their decision.

```text
Mode (synthetic / recorded / live observation)
Owner, time zone, timestamp and playbook revision
Rule source, schema version, match, epoch and tick interval
Input references and hashes, program revision, commands and seeds
Expected result and assumptions
Observed result and supporting packet or trace IDs
Human interventions, missing evidence and unresolved risks
Next owner, decision and condition for stopping
```

4. Have another teammate rerun from the same inputs. Compare classifications, arithmetic and cited IDs. Prose may differ. Investigate mismatches before claiming a result. A live simulation advances, so reproduce decisions against a recorded interval.

## Combined offline drill

Give the reviewer this synthetic scenario. No external actions.

> Company enrollment already exists. A queue response is successful. The stream stops after sequence 41 and resumes at 60 in the same epoch. The earliest retained sequence is 55. A later state snapshot shows the vehicle in orbit. A human authorized the mission. A proposed compute investment has no cost estimate.

**Expected handoff.** Skip registration. Recover 55–59 if available and mark 42–54 unavailable from the server. Report observed orbit separately from the missing receipt. Preserve human attribution. Defer investment ranking until costs are known. If the demo claims full autonomous execution, correct it.
