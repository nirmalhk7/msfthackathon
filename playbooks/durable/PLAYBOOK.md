# Plan recovery with Durable Intelligence

Pick one operation that crosses a worker restart or communication outage. Use the [partner resources](https://mntnview-hack.durableintel.com/resources) for onboarding and the [wire protocol](https://mntnview-hack.durableintel.com/docs/protocol) for match outcomes. At kickoff, verify the available workflow and tracing features against the supplied SDK.

## Trace one interrupted operation

1. Identify the original decision, input tick, approved budget, intended action and evidence of completion. Decide which facts belong in workflow history and which must come from the company stream.
2. Mark the last durable checkpoint before submission. Plan to retain the original action identity and idempotency key across retries. Never put credentials in the history.
3. Walk through a restart before submission, after queue acceptance and after receipt. For each case, ask what the replacement worker can prove. A missing local response leaves the server outcome unknown.
4. Reconcile against the [action journal and stream](../stream/PLAYBOOK.md). Resume dependent work only from a confirmed outcome. If the receipt expired, identify independently verified state and keep unresolved effects explicit. Avoid blind retries of paid tests or registration.
5. During the event, pair a redacted Durable trace with checkpoint times, worker change, match receipt and final state. Explain exactly what persisted and where a human intervened.

**Synthetic rehearsal.** A worker recorded queue acceptance and stopped. Its replacement finds one successful receipt for the same action in the journal. A delayed copy arrives later.

**Expected result.** Count one successful action. Resume from the confirmed outcome without resubmission. If no matching receipt exists, classify it as unresolved and hold dependent spending.
