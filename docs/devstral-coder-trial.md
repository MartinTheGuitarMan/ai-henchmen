# Devstral Small 2 (24B, 4-bit) as a coder: trial

Status: prepared 2026-11-10, criteria fixed before any run. Not run yet; waits until the laptop is free (the model is
in use in LM Studio by hand). Invented tasks only, same 25 tasks and sandbox as the Gemma trial.

TLDR: testing whether a 24B coding model can solve our 25 code tasks, one shot and with the retry loop, because Martin
wants to use it as a coder in ai-henchmen; the criteria below are fixed before any result.

## Setup
- Model `devstral-small-2:24b-instruct-2512-q4_K_M` (15.2 GB) on the Air's Ollama (automated jobs use Ollama, never
  LM Studio, which is for Martin's own testing). By hand in LM Studio (a different 4-bit build) he saw about 10 s to
  first token and 9.3 tokens/s.
- Stage A, one shot: `scripts/gemma_trial/probe.py devstral-small-2:... <25 ids> plain` (no `think` key sent, the model
  has no thinking mode), temperature 0, 6000 token cap, graded by `grade.py` in the Docker sandbox on the Mini (VM
  started on the Mini with `vm.sh`).
- Stage B, retry loop (only if A passes): `bench/code_loop.py` with a roster entry for this Ollama model: up to 3
  attempts, failures of the visible tests fed back, scored on hidden and held-out tests.
- Memory: 15 GB on a 24 GB laptop, so the night guard for this job is 40% free before loading (not 15%) and nothing
  else loaded.

## Criteria (fixed now)
- Stage A pass: at least 21 of 25 (the Gemma 12B level) with no empty answers. Interesting: 19-20 of 25 if it solves
  `cx_expression` or `cx_ini_parser`, which every model so far fails. Fail: under 19.
- Stage B pass: at least 23 of 25 after the retry loop, and held-out score not more than 2 tasks below the visible
  score (no fitting to the visible tests).
- Always record tokens/s, time per task and total time. Coder verdict combines both: a model that passes A but
  takes more than 3 times the Gemma 12B time per task is "good but slow", not "route to it".

## Not in this trial
- Agentic use (Devstral driving its own tool loop). That is an agent, so it needs its own guards and eval under the
  repo's agent rules; decide after this trial.

## Result, Stage A (2026-11-11, night run 2026-11-10)
Devstral Small 2 24B (Ollama q4_K_M), one shot, 25 tasks, Air: **14 of 25** (by the fixed criteria: fail, under 19). Solved none of cx_expression, cx_ini_parser, cx_ttl_cache, cx_template; also missed parse_duration, slugify, parse_csv_line, toposort, flatten_dict. Output was short (250 to 1600 tokens per task, all finish=stop), so this is not a length problem: the model answers fast and wrong on this set. Stage B (retry loop) is not run, as set in the criteria. Files: `bench/results/2026-11-10-devstral/`.
