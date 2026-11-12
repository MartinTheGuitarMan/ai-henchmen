# gpt-oss:20b and qwen3.5:9b coder trial (2026-11-11)

TLDR: two more small local models tested on the same 25 coding tasks, because the Qwen2.5-coder family failed (14b 11/25, 7b 6/25); the criteria below were fixed before any run.

Same harness, same 25 tasks, one shot, graded in the sandbox on the Mini. Same criteria as the Qwen coder trial:
- PASS: at least 21 of 25 pass in one shot.
- INTERESTING: 19 or 20, only if `cx_expression` or `cx_ini_parser` is solved.
- FAIL: under 19.

| Model | Where | Variant | Prediction |
|---|---|---|---|
| gpt-oss:20b (about 14 GB) | Air, night, after qwen3-coder:30b | `qwen_think` (think on, temp 1.0, 16000 tokens) | 17-21 |
| qwen3.5:9b | Mini, daytime | `qwen_instruct` (think off, Qwen's recommended sampling) | 12-17 |

Reference: Gemma 12B thinking-off 21/25, Gemma 26B 19, Qwen3.8 18-19, Devstral 14, Qwen2.5-coder 14b 11, 7b 6.
Excluded: glm-4.7-flash (about 19 GB 30B-A3B, not the 9B the aggregator quoted), qwen3.6:27b (older sibling of Qwen3.8, expected the same).
Results: see `bench/results/2026-11-11-gptoss20b-air` and `...-qwen35-9b-mini`.

## Verdicts (2026-11-12, against the criteria above, which were fixed before the runs)

| Model | Variant | Solved | Prediction | Verdict |
|---|---|---|---|---|
| gpt-oss:20b | `qwen_think` | **23/25** (22/25 if `cx_template` is not counted, see below) | 17-21 | **PASS** (21 or more), above the predicted range and above the Gemma 12B reference (21) |
| qwen3.5:9b | `qwen_instruct` (think off) | 11/25 (`cx_expression` 2/31, `cx_ini_parser` 0/22) | 12-17 | **FAIL** |

gpt-oss:20b details (Air, one shot, 16000-token cap, nothing hit the cap):
- Unsolved: `cx_expression` (8/31) and `cx_ini_parser` (10/22). The hardest two stay out of reach, as for every model so far.
- Slowest task `parse_csv_line` 321 s, `cx_template` 219 s, `cx_expression` 165 s; most tasks 10-100 s. Roughly half an hour for the 25 tasks.
- Caveat: `cx_template` is graded `ok` (exit code 0, no failed test) but only 15 of 24 tests were counted as passed; the rest are probably skipped or share names. Counted as solved by the grader's own rule. Even without it the score is 22/25, still a PASS. Worth a look at the sandbox parser before the retry loop.
- Not yet tested: that a second run gives the same score (sampling temperature 1.0), and the retry loop `bench/code_loop.py`. The criteria call this PASS "worth routing to, next step is the retry loop".

qwen3.5:9b with thinking off is far below the bar; thinking-on was not tried (the 6000-token cap on the Mini made `cx_template` end in `length`).

## Qwen coder trial, all verdicts
qwen2.5-coder 14b 11/25 FAIL, 7b 6/25 FAIL, qwen3-coder:30b 15/25 FAIL (`cx_expression` 7/31, `cx_ini_parser` 13/22). Only gpt-oss:20b passed.
