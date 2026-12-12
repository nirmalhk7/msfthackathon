# Reconcile the company stream

Read the [wire protocol](https://mntnview-hack.durableintel.com/docs/protocol). Use sanitized local packets, checkpoint and action journal. Keep credentials and private messages out of reports. Never contact the server or retry actions during this review.

1. Record the server schema revision, stream epoch, sequence bounds and tick range. Count ticks separately from packets. At normal speed the 16-tick history lasts about 16 seconds.
2. Check that the reader stores each raw packet and its cursor together in one transaction. Deduplicate on (stream_epoch, seq). Treat a changed epoch or regressed server head as a reset. Preserve prior history separately.
3. For lag, check evidence of paginated recovery via GET /v1/company/stream?after_seq=N&limit=1000 from the last durable cursor while has_more is true. If history expired, mark the gap permanent. A state snapshot cannot recreate missing receipts or playback.
4. Match each proposed action to its journal, queue response, any delayed command and eventual action_receipt. Use the live schema's correlation fields. Mark ambiguous matches unknown. Never infer success from HTTP 200 or deduplication. Hold dependent operations until reconciled.
5. Check that one executor owns writes. Strategy workers read the durable history. Test disconnect, duplicate delivery, restart during persistence and delayed execution offline. For ambiguous submissions preserve the original idempotency key. Never blindly repeat registration or paid qualification.

Return a cursor, unresolved intervals, duplicate count, per-action outcome and safe next step. Cite supporting packet identifiers.

**Rehearsal.** Epoch A has durable sequence 10. Incoming 11, 11, 13. Backfill returns 12, 13. A new hello starts epoch B at 1. Expect three new unique A packets, two repeated deliveries, no remaining A gap and a separate B cursor. HTTP 200 without a receipt stays pending.
