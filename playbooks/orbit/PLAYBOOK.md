# Verify first orbit

Use the [quickstart](https://mntnview-hack.durableintel.com/quickstart), [simulation rules](https://mntnview-hack.durableintel.com/sim) and [VM contract](https://mntnview-hack.durableintel.com/docs/flight-vm). Review supplied records only. Do not submit actions, run paid tests or generate competition code.

1. Identify match version, assigned site, vehicle, payload, software digest, test inputs and target orbit. The example site and trajectory in the quickstart are illustrative. Flag differences between test and intended configuration.
2. Check local linter output, test command, simulator version, explicit seed list and failures. The quickstart suggests 50 successful local cases. Record actual coverage, including failures. Treat this as a practice target unless organizers mandate it.
3. Check the authorized hosted qualification result against that configuration. Separate local success, hosted qualification and actual flight. Missing evidence stays unknown. Changed configuration requires renewed review.
4. Reconcile the ordered preparation and mission receipts with the flight_playback trace and subsequent company state. Verify actual destination, assembly identity and health. On a missing trace, identify the evidence gap and report only independently proven outcomes.
5. Before proposing expansion, check available cash, confirmed inventory and the next objective. Hand the verified state to the economy reviewer.

Return a table of local tests, hosted result, execution receipts and observed orbit. Include tick, source ID and blocker for each stage.

**Rehearsal.** A local run passes 50/50, hosted qualification passed for a different digest, and a queue response exists. Report local pass, mismatched qualification, pending execution and unverified orbit.
