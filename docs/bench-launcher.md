# Bench launcher

`scripts/bench_launcher.py` runs one code-bench probe plus grading as a background job. It replaces the one-off
shell scripts (`qwen38-bench-*.sh`, `gemma-trial-*.sh`) and reuses `scripts/gemma_trial/probe.py` and `grade.py`,
`bench/sandbox.py` and `bench/code_tasks.py` unchanged (`grade.py` only reads an optional `BENCH_DOCKER_HOST`).

```bash
uv run python scripts/bench_launcher.py --name qwen38-air --model "<ollama model>" --variant think_off \
    --ollama-url http://127.0.0.1:11435 --docker-host mini --label se.qwen38.air --dry-run
```

Drop `--dry-run` to run. Dry run prints the plan and touches nothing.

## What it does, in order
1. **Preflight** (nothing has called a model yet): sets `PATH` explicitly (launchd gives a bare one), needs
   `memory_pressure`, `launchctl` (with `--label`) and `ssh` (with `--docker-host`); results dir must be inside
   `bench/results/` (default `<date>-<name>`, never `/tmp`); `criteria.md` must exist in it with a `PASS:` and a
   `FAIL:` line, written before the run; Ollama reachable and the model present (HTTP API, so no `ollama` binary is
   needed); sandbox check via `bench/sandbox.py` (if it fails, `vm.sh up` is tried once, then it checks again).
2. **Memory guard**: nothing loaded in `/api/ps`, and `memory_pressure` free >= 50% by day, >= 15% at night
   (22:00-07:00). Waits at most `--memory-wait-min` (60), then exits 3. `--no-memory-guard` skips the percentage
   (use it when Ollama runs on another machine); the "nothing loaded" check stays.
3. **Smoke test**: `fix_chunked`, `re_hex_color` first. Empty content or `finish=length` stops the run (exit 4).
   These rows are real rows in the results file.
4. **Probe**, one child process per task, rows appended to `<name>-<variant>.jsonl`. Tasks already in the file are
   skipped; the file is only ever appended to. An existing `DONE` marker means nothing is done.
5. **Watchdog**: a task with no result row for `--stall-min` (30) while Ollama holds no model is a stall; any task
   is stopped at `--ceiling-min` (120). Exit 5.
6. **Grade**: `vm.sh up`, `vm.sh lease`, sandbox check, `grade.py`, `vm.sh unlease` then `vm.sh down` (always; down is lease-aware). Skipped if the
   `.graded` file already has content. `--no-grade` skips it.
7. **DONE marker**, then `launchctl remove <label>` as the last step, also after a failure, because a job from
   `launchctl submit` restarts when it exits.

Every failure writes `STATUS.json` in the results dir (`state`, `message`, `time`), prints one line on stderr and exits
non-zero. Exit codes: 2 preflight, 3 memory timeout, 4 smoke, 5 stall or failed task, 6 grading.

## Not verified
Tested with fakes only (`tests/test_bench_launcher.py`). Not run against a live Ollama, Docker, `vm.sh` or launchd.
With `--docker-host`, `vm.sh` runs on that host over ssh (a first live run showed that running it locally started the
laptop's own VM), and the lease is held by a `sleep` process on that host and released with `unlease` at the end.
