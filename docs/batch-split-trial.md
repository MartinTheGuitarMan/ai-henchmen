# Batch split trial: pass criteria (written before any run)

Status: criteria only, 2026-12-06. Nothing is built and nothing has been run. The next step after [queue-and-handoffs.md](queue-and-handoffs.md): split one minion batch (for example `classify_batch`) across two host lanes (`host-a`, `host-b`) through the handoff queue. These criteria may not be changed after the first run; a change needs a dated amendment with its reason.

## Set-up

- An invented scored set of at least 60 items with known labels, public text only (invented), so cloud-free local models serve both lanes. Two lanes with the same model and the same prompt.
- Baseline: the whole set on one lane (`host-a`), run three times. Split: the same set in two halves, one per lane, run three times. Same code check on both. Items are assigned to halves by position, fixed before the run.
- Each half is one handoff (authority 0, `privacy_class` `low`); results are joined by item id.

## Pass criteria (all must hold)

1. **Identical results.** The joined labels equal the single-host labels on every item, in all three pairs of runs (temperature 0). Any differing item fails the trial unless the same item also differs between two baseline runs (then it is excluded and listed, at most 2 items).
2. **Faster.** Median wall time of the split (submit of the first handoff to the last result) is at least 30% lower than the median baseline wall time, on a set of 50 or more items. Queue overhead (submit, status, result checks) is inside the wall time.
3. **No privacy-gate change.** The diff of the work contains no change to `router._gate`, `PrivacyRefused` handling, the `sensitive` default or the lane `allows` default. A planted `restricted` handoff to a lane that does not allow it is refused, and a `personal` item is never sent to a cloud lane.
4. **A planted bad output is still caught.** In one split run a fake worker returns, for one item, a label outside the allowed set; the code check must reject it exactly as in the single-host run, and the joined result must mark that item failed rather than guessed. A second plant, a code-style result without tests, must be rejected by the result check.
5. **Accounting.** Every handoff has exactly one ledger row, with no free text, and the rows' lanes and hosts match where the work ran.
6. **No unrecovered failure.** No lost or duplicated items: the joined item ids equal the set ids exactly.

## Fail handling

A failed criterion is logged with its reason in this file, dated, and the split stays out of routing. Passing it adds the split to `route_options` as an option, still advice only.
