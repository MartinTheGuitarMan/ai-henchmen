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
