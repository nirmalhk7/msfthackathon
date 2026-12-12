# Plan the Azure deployment

Use the [starter repository procedures](../../README.md#table-of-contents) and [event resources](https://mntnview-hack.durableintel.com/resources). Bring the starter revision, designated trial owner, intended services and redacted setup results.

## Before kickoff

1. Confirm which teammate owns the Azure subscription and which teammates have assigned access. Procedures 1 and 2 belong to the trial owner. GitHub access and Azure access are separate.
2. Compare the setup revision with Microsoft's [provider registration update](https://discord.com/channels/1578549542167511050/1579463291640483871). Check required providers against the selected services. Record each as registered, pending or unknown. A completed bootstrap alone cannot establish readiness.
3. Use Procedures 3 and 4 to list service access and optional development tools. Identify the budget owner, secret storage location and cleanup owner. Keep secret values outside notes and source control.

## Deployment decision for build time

Choose a single VM with persistent disk if the team can operate it quickly. For Container Apps, plan one active writer, a continuously running replica and persistent storage. Confirm that the selected database supports the storage arrangement. Decide who checks restart behavior and who can stop spending.

During the build window, record the last durable cursor, restart a test instance away from the live match, and compare the recovered cursor and duplicate count. Show redacted Azure logs alongside the [stream review](../stream/PLAYBOOK.md). Label the test environment.

**Synthetic rehearsal.** The bootstrap completed, a required provider still says Registering, and the database sits on disposable storage.

**Expected result.** Mark deployment readiness blocked. The subscription owner verifies registration and the infrastructure owner identifies persistent storage. A successful restart test must demonstrate that the cursor survived.
