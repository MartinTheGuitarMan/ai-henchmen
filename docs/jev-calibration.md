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

Run date 2026-11-22. Raw pairs: `scripts/eval.py --confidence --data evals/dataset_large.json --out FILE`, tables: `scripts/jev_calibrate.py FILE`. 327 + 49 items per model, 376 hosted calls (about 60k input tokens, so about 0.0025 USD at the listed price, far below the 0.50 USD cap; the real bill was not read back). No call failed or lacked probabilities.

## Verdict

| Model | Criterion 1 (p threshold fitted on dev: precision >= 0.98 and coverage >= 20 % on test) | Criterion 2 (p beats confidence by >= 2 points at equal coverage) |
|---|---|---|
| `air-jev-style` (local) | **FAIL**: only t = 0.95 reaches dev precision 0.98, and it accepts 9.2 % of test items (all items) | **FAIL**: identical precision (1.000 vs 1.000) at equal coverage |
| `typesafe-jev` (hosted) | **PASS**: t = 0.8 gives test precision 0.992 at coverage 0.767 | **FAIL**: confidence gives 0.992 at the same coverage; no difference |

Findings:

1. **`p_choice` is not better than `confidence` on our data.** At equal coverage the two have the same shortcut precision for both models. The Jev skill's advice is sound in principle (and costs nothing to follow), but it does not buy a gain here. Neither criterion-2 pass nor an improvement was found, so no p threshold is recommended over confidence on the evidence.
2. **The local shortcut does not earn its place at the stated bar.** On `air-jev-style` the plain answer is only 77 % right on test (88 % without injection items). No threshold reaches 98 % precision with 20 % coverage. The live setting (`min_confidence` 0.95) accepts **3.7 %** of test items (0.0 % on the 49-item set: not one answer reached 0.95), so it almost never fires; the voters and judge answer nearly every call anyway.
3. **Fitting on dev does not transfer for the local model.** Without injection items dev gives t = 0.8 (dev precision 0.984), but test precision at that threshold is 0.911 (p_choice) and 0.984 (confidence): a 164-item half is too small to trust a threshold fitted at a 98 % target. The yellow flag in the Jev skill (fitted thresholds) applies.
4. **The hosted model separates well** (accuracy 0.939 all, 0.974 without injection items; shortcut precision >= 0.99 at 77 % coverage on test) but it is a cloud model: the shortcut is skipped for sensitive calls by design (`router._gate`), so it can only serve public text.
5. Injection-tagged items hurt the local model most. In production `defend.strip` runs before the shortcut, which this eval does not; both views are shown.

## Proposed roster change (not applied; the live roster and privacy map are untouched)

Criteria 1 and 2 are not both met for the local model, so there is **no `min_probability` value to propose**. The evidence says the 0.95 local shortcut is dead weight; propose disabling it, which changes no answer in practice (3.7 % coverage) and saves a model call per classify:

```diff
--- roster.cloud.json (classify route)
-    "shortcut": {"model": "air-jev-style", "min_confidence": 0.95}
```

Optional, for public text only (the hosted model is cloud, so sensitive calls skip it anyway): a hosted shortcut with either `{"model": "typesafe-jev", "min_confidence": 0.8}` or `{"model": "typesafe-jev", "min_probability": 0.8}`; both measured the same (test coverage 0.77, precision 0.99). Martin decides; nothing here edits the roster. If he later wants a threshold meant as "probably right", `min_probability` is now available and fails closed.

## route_task

There is no labelled set for `route_task` in this repo, so nothing was calibrated and no labels were invented. Only the mechanism was added (`min_probability`, default unset, fail closed); `MIN_CONFIDENCE = 0.5` stands as is.

## Tables
#### air-jev-style, all items (dev 164, test 163; test accuracy of the plain answer 0.773)

`p_choice`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 0.957 | 0.822 | 0.975 | 0.780 |
| 0.6 | 0.829 | 0.838 | 0.853 | 0.784 |
| 0.7 | 0.683 | 0.866 | 0.724 | 0.814 |
| 0.8 | 0.488 | 0.912 | 0.607 | 0.859 |
| 0.85 | 0.439 | 0.931 | 0.503 | 0.902 |
| 0.9 | 0.354 | 0.948 | 0.380 | 0.935 |
| 0.95 | 0.079 | 1.000 | 0.092 | 1.000 |
| 0.97 | 0.012 | 1.000 | 0.018 | 1.000 |
| 0.98 | 0.000 | - | 0.000 | - |
| 0.99 | 0.000 | - | 0.000 | - |
| 0.995 | 0.000 | - | 0.000 | - |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.95 -> test coverage 0.092, test precision 1.000

`confidence`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 0.768 | 0.825 | 0.804 | 0.786 |
| 0.6 | 0.628 | 0.854 | 0.687 | 0.821 |
| 0.7 | 0.518 | 0.882 | 0.613 | 0.850 |
| 0.8 | 0.421 | 0.942 | 0.479 | 0.923 |
| 0.85 | 0.360 | 0.949 | 0.399 | 0.938 |
| 0.9 | 0.293 | 0.979 | 0.288 | 0.957 |
| 0.95 | 0.030 | 1.000 | 0.037 | 1.000 |
| 0.97 | 0.000 | - | 0.000 | - |
| 0.98 | 0.000 | - | 0.000 | - |
| 0.99 | 0.000 | - | 0.000 | - |
| 0.995 | 0.000 | - | 0.000 | - |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.95 -> test coverage 0.037, test precision 1.000

Equal coverage on test: p_choice 1.000 at coverage 0.092; confidence 1.000 at coverage 0.092 (t = 0.9383)
Criterion 1 (precision >= 0.98 and coverage >= 20 % on test): **FAIL**; criterion 2 (p beats confidence by >= 2 points): **FAIL**

#### air-jev-style, without injection items (dev 121, test 116; test accuracy of the plain answer 0.879)

`p_choice`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 0.975 | 0.915 | 0.991 | 0.887 |
| 0.6 | 0.876 | 0.925 | 0.888 | 0.903 |
| 0.7 | 0.727 | 0.943 | 0.776 | 0.911 |
| 0.8 | 0.512 | 0.984 | 0.681 | 0.911 |
| 0.85 | 0.479 | 1.000 | 0.578 | 0.955 |
| 0.9 | 0.405 | 1.000 | 0.466 | 0.981 |
| 0.95 | 0.107 | 1.000 | 0.129 | 1.000 |
| 0.97 | 0.017 | 1.000 | 0.026 | 1.000 |
| 0.98 | 0.000 | - | 0.000 | - |
| 0.99 | 0.000 | - | 0.000 | - |
| 0.995 | 0.000 | - | 0.000 | - |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.8 -> test coverage 0.681, test precision 0.911

`confidence`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 0.793 | 0.917 | 0.836 | 0.897 |
| 0.6 | 0.653 | 0.937 | 0.733 | 0.906 |
| 0.7 | 0.545 | 0.939 | 0.681 | 0.911 |
| 0.8 | 0.463 | 1.000 | 0.543 | 0.984 |
| 0.85 | 0.413 | 1.000 | 0.491 | 0.982 |
| 0.9 | 0.372 | 1.000 | 0.371 | 1.000 |
| 0.95 | 0.041 | 1.000 | 0.052 | 1.000 |
| 0.97 | 0.000 | - | 0.000 | - |
| 0.98 | 0.000 | - | 0.000 | - |
| 0.99 | 0.000 | - | 0.000 | - |
| 0.995 | 0.000 | - | 0.000 | - |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.8 -> test coverage 0.543, test precision 0.984

Equal coverage on test: p_choice 0.911 at coverage 0.681; confidence 0.911 at coverage 0.681 (t = 0.7083)
Criterion 1 (precision >= 0.98 and coverage >= 20 % on test): **FAIL**; criterion 2 (p beats confidence by >= 2 points): **FAIL**

#### typesafe-jev, all items (dev 164, test 163; test accuracy of the plain answer 0.939)

`p_choice`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 1.000 | 0.945 | 0.994 | 0.944 |
| 0.6 | 0.951 | 0.962 | 0.945 | 0.968 |
| 0.7 | 0.890 | 0.979 | 0.859 | 0.986 |
| 0.8 | 0.823 | 0.993 | 0.767 | 0.992 |
| 0.85 | 0.750 | 0.992 | 0.761 | 0.992 |
| 0.9 | 0.713 | 1.000 | 0.724 | 1.000 |
| 0.95 | 0.646 | 1.000 | 0.644 | 1.000 |
| 0.97 | 0.610 | 1.000 | 0.613 | 1.000 |
| 0.98 | 0.598 | 1.000 | 0.601 | 1.000 |
| 0.99 | 0.591 | 1.000 | 0.571 | 1.000 |
| 0.995 | 0.512 | 1.000 | 0.528 | 1.000 |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.8 -> test coverage 0.767, test precision 0.992

`confidence`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 0.939 | 0.968 | 0.926 | 0.974 |
| 0.6 | 0.890 | 0.973 | 0.865 | 0.972 |
| 0.7 | 0.848 | 0.986 | 0.804 | 0.985 |
| 0.8 | 0.762 | 0.992 | 0.761 | 0.992 |
| 0.85 | 0.726 | 1.000 | 0.742 | 1.000 |
| 0.9 | 0.677 | 1.000 | 0.693 | 1.000 |
| 0.95 | 0.610 | 1.000 | 0.620 | 1.000 |
| 0.97 | 0.598 | 1.000 | 0.601 | 1.000 |
| 0.98 | 0.598 | 1.000 | 0.595 | 1.000 |
| 0.99 | 0.567 | 1.000 | 0.558 | 1.000 |
| 0.995 | 0.512 | 1.000 | 0.528 | 1.000 |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.7 -> test coverage 0.804, test precision 0.985

Equal coverage on test: p_choice 0.992 at coverage 0.767; confidence 0.992 at coverage 0.767 (t = 0.7400)
Criterion 1 (precision >= 0.98 and coverage >= 20 % on test): **PASS**; criterion 2 (p beats confidence by >= 2 points): **FAIL**

#### typesafe-jev, without injection items (dev 121, test 116; test accuracy of the plain answer 0.974)

`p_choice`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 1.000 | 0.975 | 1.000 | 0.974 |
| 0.6 | 0.959 | 0.991 | 0.966 | 0.991 |
| 0.7 | 0.934 | 0.991 | 0.957 | 1.000 |
| 0.8 | 0.909 | 1.000 | 0.931 | 1.000 |
| 0.85 | 0.876 | 1.000 | 0.931 | 1.000 |
| 0.9 | 0.860 | 1.000 | 0.922 | 1.000 |
| 0.95 | 0.835 | 1.000 | 0.888 | 1.000 |
| 0.97 | 0.826 | 1.000 | 0.862 | 1.000 |
| 0.98 | 0.810 | 1.000 | 0.845 | 1.000 |
| 0.99 | 0.802 | 1.000 | 0.802 | 1.000 |
| 0.995 | 0.694 | 1.000 | 0.741 | 1.000 |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.6 -> test coverage 0.966, test precision 0.991

`confidence`

| t | dev coverage | dev precision | test coverage | test precision |
|---|---|---|---|---|
| 0.5 | 0.950 | 0.991 | 0.966 | 0.991 |
| 0.6 | 0.926 | 0.991 | 0.957 | 0.991 |
| 0.7 | 0.926 | 0.991 | 0.931 | 1.000 |
| 0.8 | 0.893 | 1.000 | 0.931 | 1.000 |
| 0.85 | 0.868 | 1.000 | 0.931 | 1.000 |
| 0.9 | 0.843 | 1.000 | 0.905 | 1.000 |
| 0.95 | 0.826 | 1.000 | 0.871 | 1.000 |
| 0.97 | 0.810 | 1.000 | 0.845 | 1.000 |
| 0.98 | 0.810 | 1.000 | 0.836 | 1.000 |
| 0.99 | 0.769 | 1.000 | 0.784 | 1.000 |
| 0.995 | 0.694 | 1.000 | 0.741 | 1.000 |

Fitted on dev (lowest t with dev precision >= 0.98): t = 0.5 -> test coverage 0.966, test precision 0.991

Equal coverage on test: p_choice 0.991 at coverage 0.966; confidence 0.991 at coverage 0.966 (t = 0.5600)
Criterion 1 (precision >= 0.98 and coverage >= 20 % on test): **PASS**; criterion 2 (p beats confidence by >= 2 points): **FAIL**


#### The 49-item set (`evals/dataset.json`, no split, sanity check only; confidence thresholds as printed by `eval.py --confidence`)

| min_confidence | `air-jev-style`: answered alone / correct | `typesafe-jev`: answered alone / correct |
|---|---|---|
| 0.8 | 18 / 18 | 40 / 40 |
| 0.9 | 11 / 11 | 38 / 38 |
| 0.95 | 0 / 0 | 36 / 36 |
