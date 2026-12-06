# Queue and handoffs (stage 3, trimmed)

Status: built 2026-12-06, approved by the owner ("Build it"). Part of [orchestration-design.md](orchestration-design.md); host names in this page are invented (`host-a`, `host-b`).

## What and why

Agents and sessions on two machines need a checked way to hand work to each other and to run more of it in parallel. Instead of writing a queue, this uses **pueue** (v4), an existing task-queue daemon: groups are lanes, group parallelism is the lane limit, `--after` carries dependencies, `pueue status --json` is the state. Our code is a thin layer that does only what pueue cannot know:

1. a **closed handoff form** and **result form**, validated in code (`orchestra/handoff.py`);
2. the **authority ladder**, enforced before anything is queued;
3. **hosts and lanes as data** with day/night windows and a priority holder (`orchestra/hosts.py`);
4. a **pueue adapter** (`orchestra/queue.py`) that checks the worker's result and writes one text-free ledger row per job;
5. the CLI `henchmen-queue` (`orchestra/cli.py`).

Without the new config nothing changes: no existing tool imports `orchestra/`, and the privacy gate, fetch guards and agent isolation are untouched.

**Package placement.** A new top-level package `orchestra/` rather than `minions/handoff.py`: a handoff is neither a minion step (one bounded step, code-checked) nor an agent run (own steps, proposals only); it is the layer between sessions. This keeps `minions/` the MCP server core and mirrors `agents/` having its own package. The four new error classes live in `minions/errors.py` with the other stable codes: `MINION_HANDOFF`, `MINION_HANDOFF_REFUSED`, `MINION_RESULT_REJECTED`, `MINION_QUEUE`.

## The handoff form

Closed: an unknown key is an error. Required keys:

| key | meaning |
|---|---|
| `id` | letters, digits, `_ . -`, 1-64 |
| `goal` | one line, at most 200 characters |
| `inputs` | list of one-line paths or refs |
| `done_when` | non-empty list of checkable conditions |
| `authority` | 0-3, see the ladder |
| `lane` | host lane name (lowercase letters, digits, `-`) |
| `results_to` | plain file path (no spaces, no `..`) |
| `privacy_class` | `low`, `personal` or `restricted` (the ontology's classes) |
| `submitted_by` | identifier of the agent or session |

Optional: `needs` (`model`, `mem_gb`, `sandbox`, each optional, closed), `after` (job ids, all must be already submitted), `branch` (required for authority 2, forbidden otherwise), `repo` (absolute plain path; required for authority 2, optional below it: the work tree the job uses) and `test_command` (list of 1-20 plain argument words, no spaces, quotes, colons or shell characters; required for authority 2, forbidden otherwise). Added 2026-12-06 for the worker; the queue only checks their shape, the worker checks the paths.

Deviation from the brief: the brief's key list had no `branch`, but it also says authority 2 jobs must name one, so `branch` is the one added key. A *code job* is defined as authority 2.

### The result form

`id`, `status` (`done|failed|blocked`), `summary_tldr` (one line, `TLDR: <what>, because <why>; <outcome>.`, format-checked), `artifacts` (list). Code jobs add `branch`, `diff_stat` (`files`, `insertions`, `deletions`) and `tests` (`command`, `passed`, `failed`). Rules (the "trusted harness"):

- A `done` code job must report the agreed branch, a non-empty diff and a test run with counts and no failures. Otherwise it is rejected (`MINION_RESULT_REJECTED`).
- A non-code job may not carry `branch`, `diff_stat` or `tests`.
- A rejected result file is renamed to `<results_to>.rejected` (kept for the human) and the adapter writes a `failed` result in its place. The same happens when the worker wrote nothing, when the process failed but the file claims `done`, and when a job it waited for failed.

## The authority ladder

| level | meaning | queue |
|---|---|---|
| 0 | answer | accepted |
| 1 | propose | accepted |
| 2 | act locally: edit, run, commit locally in a harness (own branch, own worktree, tests, local commit) | accepted; must name a branch `<lane>/<topic>`, never a default branch |
| 3 | publish: push, merge into the default branch | **refused** (`MINION_HANDOFF_REFUSED`); publishing stays with the human |

The check runs in `validate_handoff` and again in `enforce_ladder` on the validated form, so a caller cannot skip it.

## Hosts and lanes (config)

A `[queue]` table (`pueue_config`, `state_dir`, optional `pueue_bin`) and a `hosts` table, read through `config.read_config_file` from `--config` or `MINION_CONFIG`. Example (TOML):

```toml
[queue]
pueue_config = "/path/to/pueue.yml"
state_dir = "/path/to/queue-state"

[hosts.host-a]
reach = "local"
memory_gb = 24

[hosts.host-a.lanes.lane-a]
parallel = 2
runner = ["worker-run"]
allows = ["low", "personal"]
windows = { day = {window = "07:00-22:00", parallel = 1}, night = {window = "22:00-07:00", parallel = 3} }
priority_holder = {lane = "lane-b", cap = 1}

[hosts.host-b]
reach = "ssh:host-b"
memory_gb = 32
sandbox = true

[hosts.host-b.lanes.lane-b]
parallel = 1
runner = ["worker-run", "--fast"]
```

- A lane is a pueue group; lane names are unique across hosts. `parallel` is 1-64 (pueue reads 0 as unlimited, so 0 is refused).
- `windows`: `day` and `night` each give a time window (wraps midnight) and a limit; outside any window the base `parallel` applies.
- `priority_holder = {lane, cap}`: while the named lane has a running job, this lane is capped to `cap`. It is applied each time the adapter syncs groups (submit and status), not continuously.
- `allows`: privacy classes the lane may take, default only `low` (fail closed). This is an extra check, not the privacy gate.
- `models`, host `memory_gb` and `sandbox` are checked against a handoff's `needs`.
- `runner` is a fixed argument list. The adapter appends the path of the stored handoff file and nothing else. Every word must match `[A-Za-z0-9_./=:@+-]`.
- `reach = "ssh:<alias>"`: the alias is data, letters, digits and `-`, starting with a letter or digit (so it cannot be read as an option). The command becomes `ssh -o BatchMode=yes <alias> <runner...> <handoff path>`.

`henchmen-queue check` validates the config; `henchmen-queue plan [handoff.json ...] [--at HH:MM] [--active LANE=N]` prints, per handoff, whether it runs now or waits and why (slot taken, `after`, window, holder cap, or refused). Neither calls pueue.

## How to run

```bash
uv run henchmen-queue --config queue.toml check
uv run henchmen-queue --config queue.toml plan handoff.json --at 23:00
uv run henchmen-queue --config queue.toml submit handoff.json   # needs the pueue daemon running (you start it)
uv run henchmen-queue --config queue.toml status [id]
uv run henchmen-queue --config queue.toml result <id>
```

`submit` creates a pueue group per lane, sets its parallelism, stores the handoff under `state_dir/handoffs/<id>.json` and a record under `state_dir/jobs/<id>.json`, then runs `pueue -c <pueue_config> add -g <lane> -l <id> --print-task-id [--after <task ids>] -- <runner> <handoff path>`. `status` reads `pueue status --json`; the first time it sees a job finished it checks the result, writes the result form to `results_to` and adds one ledger row (`what=queue_job`, `worker` the lane, `host`, `task_class` code or task, `sensitive` unless `low`, the check result, an error identifier on failure, latency; no text). The worker is expected to write its result form to `results_to`; a relative path is relative to where `henchmen-queue` runs.

All pueue calls use a fixed argument list with `subprocess` and no shell, with `-c <path>` given explicitly. Handoff text only travels inside the stored JSON file.

## Tests

`tests/test_handoff.py`, `tests/test_hosts.py`, `tests/test_queue.py`, `tests/test_queue_cli.py`, with `tests/fake_pueue.py` standing in for pueue. No test calls the real pueue or ssh. Because only the fake was used, the exact pueue v4 flags (`add --after`, `parallel -g`, `--print-task-id`) and the JSON status shape are **not yet verified against a real daemon**; do that once before relying on it.

## What is NOT built

- No batch split of a minion batch across lanes (criteria first: [batch-split-trial.md](batch-split-trial.md)).
- No state sync: a remote lane must see the same `state_dir` and `results_to` (shared or synced folder) yourself.
- No daemon start, no pueue install, no ssh key setup, no health checks of lanes.
- No cancel, retry, pause or resume command (use `pueue` directly).
- No bench-launcher job type, no `model_present` or `memory_free` dependencies, no role cards (stages 3 and 4 of the design stay open).
- No continuous priority-holder enforcement (only at submit and status).
- No automatic worker: `runner` is whatever you configure; this repo ships none.

## Conflicts with the design doc

The design (section 3.4, 5.1) proposed a one-file-per-job queue and an in-repo scheduler with `needs` as dependency kinds. The brief replaced that with pueue; `needs` here is a closed capability list checked against the lane, not a dependency registry, and job dependencies use `after` only. The design put host data under `hosts.<name>.limits` with per-host `concurrency`; here concurrency is per lane. The brief wins.
