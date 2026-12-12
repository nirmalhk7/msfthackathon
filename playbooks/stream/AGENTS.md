# Stream recovery

Follow the [local playbook](PLAYBOOK.md). Use the [team run record](../../PLAYBOOKS.md#repeat-a-run) for handoffs. For rehearsal, use the supplied synthetic case and compare the result with the expected outcome.

Review sanitized packets offline. Group by epoch and distinguish packet sequence numbers from simulation ticks. Preserve missing intervals even when later state is available.

Hand the mission lead a durable cursor, gap ranges and receipt status. Do not retry commands or connect to the match.
