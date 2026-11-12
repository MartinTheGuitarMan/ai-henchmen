# Qwen coder family trial (set 2026-11-11, before any run)

Question: does a Qwen coder model beat or match Gemma 4 12B (thinking off) as a local coder in ai-henchmen? Martin asked on 2026-11-11 to test the family.

## What is tested, and what is not
| Model (Ollama) | Size | Where | Why |
|---|---|---|---|
| `qwen3-coder:30b` | 30B MoE, 3B active, q4_K_M, 18 GB | Air, night only | the family's flagship that fits; fast per token because only 3B is active |
| `qwen2.5-coder:14b` | dense, q4_K_M, 9 GB | Mini, daytime | mid size, fits the 16 GB Mini |
| `qwen2.5-coder:7b` | dense, q4_K_M, 4.7 GB | Mini, daytime | small end, where a coder model could beat a general one |
Not tested: `qwen3-coder-next` (80B, about 50 GB) and `qwen3-coder:480b` do not fit on either machine; `qwen2.5-coder:32b` (20 GB) leaves no margin on the 24 GB Air and is slow; it is added only if `qwen3-coder:30b` passes and Martin wants it.

## Method (same as the Gemma and Devstral trials)
25 tasks (the code bench), one shot through `scripts/gemma_trial/probe.py` variant `plain` (no think flag, temperature 0, the bench's system prompt), run by `scripts/bench_launcher.py` on Ollama only (never LM Studio), graded in the Mini's sandbox. Models run one at a time, never together. Memory: by day nothing else loaded and at least 50 percent free on the machine that runs the model; at night the launcher's night rule (nothing loaded, at least 15 percent free before loading). Local text only; no cloud.

## Reference scores (same 25 tasks)
Gemma 4 12B thinking off 21 of 25; Gemma 4 26B 19; Qwen3.8-27B IQ3_XXS 18 to 19; Devstral Small 2 24B 14.

## Predictions (written before the run)
`qwen3-coder:30b` 20 to 23 (best of the family); `qwen2.5-coder:14b` 16 to 19; `qwen2.5-coder:7b` 12 to 16. Neither Qwen2.5 size is expected to solve cx_expression or cx_ini_parser.

## Criteria, per model
- PASS (worth routing to, next step is the retry loop `bench/code_loop.py`): at least 21 of 25.
- INTERESTING: 19 or 20 of 25 and at least one of cx_expression, cx_ini_parser solved.
- FAIL: under 19, or no better than the Mini/Air Gemma 12B on speed at the same score.
- Also recorded: tokens per second, seconds per task, any empty answer or `finish=length`. "Good but slow" if more than 3 times Gemma 12B's time per task at a passing score.
- A model that cannot be loaded (memory) is recorded as "does not fit", not as a failure of the model.
- Agentic use (tool calling, repo edits) is out of scope here.

## Verdicts (2026-11-12)
qwen2.5-coder 14b 11/25 FAIL. qwen2.5-coder 7b 6/25 FAIL. qwen3-coder:30b 15/25 FAIL (`cx_expression` 7/31, `cx_ini_parser` 13/22). The follow-up models (gpt-oss:20b 23/25 PASS, qwen3.5:9b 11/25 FAIL) are in `gptoss-qwen35-trial.md`.
