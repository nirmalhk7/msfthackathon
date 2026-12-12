# Offline rehearsal kit

From the repository root, use Python 3.11 or newer. Everything runs locally with the standard library. The exercise cards in `scenario.json` describe a fictional company. Their labels and order IDs belong to this exercise.

```sh
python3 practice/drill.py doctor
python3 practice/drill.py replay
python3 practice/drill.py replay --case conflict
python3 practice/drill.py replay --case rollback
python3 practice/drill.py investment
python3 practice/drill.py investment --cash 1500 --pending 300 --reserve 400
python3 practice/drill.py claim order-2
python3 practice/drill.py claim orbit --scope live
python3 practice/test_drill.py
```

**Read the replay.** A/3 arrives before A/2. The exercise serializes its state to memory and reloads it. On reconnect A/2 fills the hole and a second A/3 counts as a duplicate. Later A/4–6 expire and A/7 is recovered. Epoch B starts a separate sequence. A receipt with no order ID cannot settle a queued order. The conflict and rollback variants pause for human review. This models checkpoint reasoning only. Process-crash durability and server reconnect behavior need independent tests during the build.

**Compare cash.** In the sample, 120 ticks remain and deployment takes 20. Two units per tick at $8 each, less $4 running cost, yield a $12 net margin. At a $6 price the margin falls to $8. A $1,000 purchase thus gains $200 over holding in the base case and loses $200 in the downside case. Base payback takes 84 productive ticks. Try different whole-number net margins with `--margin` and `--downside`. The calculator deducts pending commitments first and keeps one priced retry in reserve. It assumes a constant margin from the end of setup to cutoff and compares cash only. Asset appraisal and debt matter for NEV.

**Check a claim.** Choose an observation and an epoch. The output cites matching synthetic packet IDs. A queued order, a receipt from the wrong epoch, or an ambiguous receipt gives insufficient evidence. Even matching exercise evidence cannot support a live claim. The doctor reports optional executable availability without logging in or starting those tools.

**At kickoff.** The [planning boundary](../PLAYBOOKS.md) records the organizer ruling on prebuilt systems. Keep this kit for practice. Start the competition build from a clean organizer-approved checkout, record its revision, and build the match system during the event. Verify any proposed reuse with the organizers first.
