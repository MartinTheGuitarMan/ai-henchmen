# Jev calibration: does a probability threshold earn the classify shortcut its place?

Status: **plan written before any run** (2026-11-22). Results are added below the line marked RESULTS, after the run; this plan section is not edited afterwards.

## Why

TypeSafe's Jev agent skill says `confidence` measures how concentrated the answer distribution is, not how likely the answer is right, and that callers should act on `probabilities[choice]`. Our classify shortcut and `route_task` threshold `confidence`. Bench notes say right answers averaged 0.72 confidence and wrong ones 0.50, so a 0.95 shortcut may almost never fire. This trial measures whether thresholding `p_choice` (= `probabilities[label]`) works better, using our own labelled data.

## Data (public, invented)

- `evals/dataset_large.json`: 327 labelled classify items (invented, public). It has a `split` field: `dev` (164 items) and `test` (163 items). **Thresholds are fitted on `dev` only and judged on `test` only** (the held-out half).
- `evals/dataset.json`: 49 labelled classify items, no split. Reported as an extra sanity check, never used for fitting.
- Both contain injection-tagged items. The eval calls the decision model the way the shortcut does, without the injection defence that runs first in production, so results are also shown without the `injection*` tags.
- Route_task has no labelled set in this repo. It gets the mechanism only; nothing is calibrated there and no labels are invented.

## Models

- `air-jev-style` (local, jev-style 0.8b decision model on the Air, port 8765). Free.
- `typesafe-jev` (hosted, `jev-latest`). Only public data goes there (the sets above are public). Cost estimate: about 376 calls x about 150 input tokens = about 60k input tokens at 0.042 USD per million input tokens, output free = **about 0.0025 USD**. Hard cap 0.50 USD; the run stops at `--max-calls` 400 for the hosted model.

## Metric

For each threshold t, separately for `p_choice` and for `confidence`, using the same items and the same model answers:

- **coverage** = share of items the shortcut would accept (value >= t);
- **shortcut precision** = share of accepted items whose label equals the expected label.

Items whose value is missing count as not accepted (fail closed). Thresholds tried: 0.50 to 0.99 in steps (0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.97, 0.98, 0.99, 0.995). Fitting rule: on `dev`, take the **lowest** threshold whose dev precision is >= 0.98 (that gives the most coverage); if none, none exists.

## Pass criteria (fixed now, before the run)

Per model:

1. **Precision and coverage:** a `p_choice` threshold, fitted on `dev` by the rule above, gives on `test` shortcut precision >= 0.98 and coverage >= 20 %.
2. **p beats confidence:** at equal coverage on `test`, `p_choice` has higher shortcut precision than `confidence` by **at least 2 percentage points**. "Equal coverage": take the `confidence` threshold whose test coverage is closest to (and not below) the p threshold's test coverage; if it cannot reach that coverage, p wins on coverage and the comparison is reported as such. The `confidence` side is given the advantage of being tuned on `test` itself.

Overall verdict: the **mechanism** (`min_probability`) merges if its tests and the full suite pass, because it changes nothing unless set. A **roster change** is only proposed if criteria 1 and 2 hold for the model in question. If no threshold meets criterion 1 for `air-jev-style`, this doc says the shortcut does not earn its place and proposes disabling it. The live roster and privacy map are not edited by this work.

## Results

(RESULTS go below this line.)
