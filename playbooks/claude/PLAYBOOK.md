# Plan Claude delegation and credit use

Check the [Anthropic announcement](https://discord.com/channels/1578549542167511050/1579463291640483871) and [partner resources](https://mntnview-hack.durableintel.com/resources). Confirm who has [Console](https://platform.claude.com/) access. At kickoff record available models, actual credit balance, rates and limits. Keep API keys private.

## Allocate one decision budget

1. Choose a decision that benefits from reasoning, such as explaining a drop in revenue. Keep arithmetic, receipt matching and the one-second telemetry loop deterministic.
2. Consider a stronger model for competing explanations and a cheaper model for independent evidence summaries. Verify the configured model for each role. The announcement names `claude-fable-5-2` and warns that cookbook defaults vary.
3. Set aside a reserve for judging. Estimate cost per complete review from planning, worker calls, verification and retries. Divide spendable credit by that cost and round down. Recalculate after measuring real usage.
4. Decide which evidence could disprove each recommendation. For a revenue drop, compare delivered units and realized prices over the same ticks. Hold a recommendation if the records are incomplete or stale.
5. During the event, save a redacted example showing inputs, alternatives, model choice, actual cost and the final verified outcome. Record rejected recommendations too. Pause new reviews when the remaining spendable balance cannot cover the next one.

**Synthetic rehearsal.** A team has $40 left and reserves $10. A planning call costs $2, four worker calls cost $0.50 each and verification costs $1. Ignore retries for this example.

**Expected result.** Each review costs $5. The team can afford six complete reviews. If one extra $2 call is needed per review, only four fit. These are practice prices.
