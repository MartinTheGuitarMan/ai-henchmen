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

## Worker (`henchmen-worker`)

Built 2026-12-06 (owner: "Build the worker"). `orchestra/worker.py`, CLI `orchestra/worker_cli.py`, tests `tests/test_worker.py` with `tests/fake_claude.py` (the real `claude` is never called by a test). Use it as a lane runner: `runner = ["henchmen-worker", "--config", "/srv/queue.toml"]`; the queue appends the handoff path. It runs `claude -p --output-format json` headless, once per handoff, and writes the result form to `results_to`. Exit code 0 whenever a result file was written (the queue reads it), 1 only if none could be written.

Rule: **the worker writes the result, runs the tests and makes the commit; the model never commits, pushes or merges.**

Config, a `[worker]` table in the same file (unknown keys are errors):

```toml
[worker]
claude_bin = "/srv/bin/claude"        # absolute
models = ["haiku", "sonnet"]          # allowed list; "opus" only if listed here AND the handoff asks via needs.model
default_model = "sonnet"              # never opus
repos_root = "/srv/repos"             # every repo and path a job touches must be inside
deny_paths = ["/srv/repos/protected"] # anything inside makes the job blocked
timeout_s = 1800
scratch_dir = "/srv/scratch"          # authority 0/1 without a repo run in a fresh dir here
# mcp_config = "/srv/mcp.json"        # optional; without it `--strict-mcp-config` means no MCP servers at all
# mcp_tools = ["mcp__minions__*"]     # optional, needs mcp_config; MCP tools the model may call, at every level
# mcp_windows = "07:00-22:00"         # optional, needs mcp_config; outside it the job runs without MCP
# token_file = "/srv/secrets/claude-token"  # optional; a long-lived token from `claude setup-token`, see below
```

What each level may do:

| level | cwd | model tools | worker does |
|---|---|---|---|
| 0 answer, 1 propose | `repo` if given, else a fresh scratch dir | `Read Grep Glob` only; `Edit Write NotebookEdit Bash WebFetch WebSearch` denied | saves the final text as `<id>.answer.md` or `<id>.proposal.md` next to `results_to`, lists it in `artifacts` |
| 2 act locally | a new work tree `<repos_root>/<repo-name>-wt-<branch with / as ->` on the new `branch`, from the repo's HEAD | `Read Grep Glob Edit Write` and exactly one Bash rule, `Bash(henchmen-sandbox-test)` (the sandbox wrapper; no host shell, no git); denied: git push, commit, merge, rebase, reset, checkout, worktree (and switch, branch, tag, stash, restore, clean, cherry-pick, add, am, pull, fetch, remote, config), curl, wget, ssh, scp, nc, web tools, `NotebookEdit`, and `Edit`/`Write` in the sandbox state dir | needs a `[sandbox]` table (see [Sandbox](#sandbox)); runs `test_command` itself **in the sandbox container** (timeout), checks the work tree's `.git` file is unchanged, stages the work (leaving out `.env*`, `.claude/`, `.gemini/`), counts the diff with `git diff --cached --numstat`, commits only if the diff is non-empty and the tests pass |
| 3 publish | never | refused (`blocked`) | never pushes or merges at any level; the work tree is left for review |

Harness details:
- Prompt: built by the worker; `goal`, `inputs` and `done_when` go in as data inside `<data>` tags, a `</data>` in the text is neutralised (any case). It goes in on stdin, because the tool lists are variadic options. `--append-system-prompt` states the level, what is allowed, that the model must not commit or push, and that it ends with `TLDR: <what>, because <why>; <outcome>.`
- Flags used (all listed by `claude --help`): `-p`, `--output-format json`, `--model`, `--permission-mode dontAsk` (anything not allowed is denied, no prompts), `--no-session-persistence`, `--setting-sources user` (project settings and hooks in the repo are not loaded), `--allowedTools`, `--disallowedTools`, `--settings` (the same allow and deny lists as JSON, plus `Read(//<deny path>/**)` per deny path), `--strict-mcp-config` and optional `--mcp-config`.
- Minions in jobs (added 2026-12-06): with `mcp_config` set, `mcp_tools` (each `mcp__<server>__<tool>` or `mcp__<server>__*`, letters, digits, `_` and `-` only; a config error without `mcp_config`) are added to `--allowedTools` and the settings allow list at every authority level, `--mcp-config` is passed, and the system prompt adds one line: narrow text steps (summarize, classify, extract, tag, find_sensitive) go to the `minions` tools first. `--strict-mcp-config` stays, so only the configured servers load. `mcp_windows` (one window like `07:00-22:00` or a list, the lane window syntax) limits this to daytime: a job that starts outside every window runs with MCP off (no `--mcp-config`, no `mcp__` allow entries, no prompt line), because the host's local models are shared with night experiments whose latency is measured and minion calls would distort it. Unset means MCP is on whenever `mcp_config` is set. Nothing about the sandbox changes: MCP servers run on the host as the operator configured them; the container still gets no network and no credentials.
- Model: `needs.model` if it is in `models`, else `default_model`. `opus` is only used when listed.
- Refused (`blocked`, nothing run): authority 3, `restricted`, a lane whose `allows` lacks the handoff's class (the worker only checks it, never relaxes it; Claude is a cloud model), `repo` or a path-like input outside `repos_root` or inside `deny_paths` (symlinks resolved), a repo that is not a git work tree top level, an existing branch or work tree path. A handoff that fails validation but still names a valid `id` and `results_to` gets a `blocked` result too.
- Login: an interactive login expires and a headless worker cannot renew it. Make a long-lived token once with `claude setup-token` (needs a Claude subscription), save it in a file only the worker's user can read (`umask 077`), and name it in `token_file`. The worker reads it per job and passes it as `CLAUDE_CODE_OAUTH_TOKEN` to the `claude` process only. Inherited `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed from every child environment (git, the worker's own test run). The token is never logged or put in a result; an unreadable or malformed file fails the job with `token_unreadable`. Put the token file inside a `deny_paths` entry so the model cannot read it. Since the sandbox (2026-12-06) model-written code no longer runs in the claude process's environment: the wrapper is the worker's own code, gives docker only `PATH`, `HOME` and `LANG`, and the container gets only the fixed allowlist, so the token never reaches code the model wrote (asserted in `tests/test_sandbox.py`).
- `failed`: timeout (the whole process group is killed), `is_error` true, bad JSON, a non-zero exit, an empty answer, failing tests, an empty diff, a failed commit, and for code jobs `sandbox_busy`, `sandbox_start_failed`, `sandbox_error`, `sandbox_unavailable`, `worktree_tampered`. Code jobs are `blocked` with `no_sandbox`, `no_sandbox_image` or `no_sandbox_wrapper`. The reason is an identifier in the TLDR (`because timeout;`), and the codes `MINION_WORKER_BLOCKED` and `MINION_WORKER_FAILED` name the two classes.
- Commit message: `<goal, at most 72 characters>`, blank line, the TLDR line, blank line, `Co-Authored-By: Claude <noreply@anthropic.com>`. The TLDR is the model's last line if it matches the result TLDR format, else one the worker composes. Hooks are off for the commit.
- Ledger: the queue writes the job row; the worker adds nothing text-bearing.

Deviations from the brief: `repo` is checked as an absolute path (the schema stays plain-characters-only), `test_command` words may not contain `:`; (superseded by the sandbox: the model no longer gets a `Bash(<command>:*)` prefix rule for the test command); `--setting-sources user` and `--permission-mode dontAsk` were added beyond the brief; denied git commands were extended; a lane's `allows` is checked when the config also has a `hosts` table.

Not built, and risks: the model's own file tools are limited only by Claude Code's permissions (the `Read` deny rules for protected paths are defence in depth, and a model that can `Read` can read outside the work tree unless the permission system stops it); the model's `Edit` and `Write` are limited to the work tree by Claude Code, not by us; test commands run in the sandbox container (see [Sandbox](#sandbox)), not with the worker's rights; staged files are limited only by `.gitignore` and the three excluded patterns (other secrets are not detected); the commit uses a fallback identity when the repo has none; no retry, no cleanup of work trees or scratch dirs, no token or cost cap, no check of the model's claims beyond tests and diff. The real `claude` flags were checked against `claude --help` only, never run.

## Sandbox

Built 2026-12-06 (owner: "Level 2 iso. A container sandbox.", for the night host). `orchestra/sandbox.py`, CLI `orchestra/sandbox_cli.py`, tests `tests/test_sandbox.py` with `tests/fake_docker.py`, `tests/fake_colima.py` and a fake `vm_stat` (`tests/sandbox_fakes.py`); no test calls real docker, colima or claude. Rule: **model-written code runs only in the sandbox container: no network, no credentials, only the work tree mounted.**

Threat model:
1. At authority 2 the model writes code and tests, and that code then runs; treat it as hostile.
2. On the host it would run with the worker user's rights: network, the long-lived Claude token in the claude process's environment, ssh agent, home directory, other repos.
3. So the model gets no host shell at all; its one command is the wrapper, and the code runs in a container with none of those.
4. The work tree is the only thing the code can change; the worker re-checks the work tree's `.git` file before any host git, because a rewritten `gitdir:` could point host git at a hostile config.
5. Out of scope: kernel or VM escapes, a malicious base image, and what the model does with its own Claude Code file tools (those stay governed by Claude Code's permissions and the deny lists).

What is isolated: network (`--network none`), the root filesystem (`--read-only`, 64 MB tmpfs at `/tmp`), user (the worker's uid:gid or `container_user`, never root), capabilities (all dropped, `no-new-privileges`), CPU, memory without swap, process count, open files, run time (the container is killed by name), the environment (only `CONTAINER_ENV`: `HOME=/tmp`, `PYTHONDONTWRITEBYTECODE`, `PYTHONUTF8`, `PATH`, `VIRTUAL_ENV`, `UV_PROJECT_ENVIRONMENT`, `UV_OFFLINE`, `UV_NO_SYNC`, `UV_CACHE_DIR`), images (`--pull never` at run time). Mounts: the work tree at `/work`, read-write, nothing else (no home, sockets, ssh agent or docker socket). docker and colima themselves get only `PATH`, `HOME` and `LANG`.
What is not isolated: the work tree itself (code can rewrite or delete any file in it, including the tests; the worker counts the diff and a human reviews it), and the VM: a Colima VM mounts host folders (at least the repos root) into the VM, so a container escape into the VM would see more than `/work`. CPU and memory use of the VM count against the host, hence the gate.

Flow for an authority 2 job: memory gate, VM up (started if needed), lease, image check, work tree, job context file, claude (only the wrapper as Bash), the worker's own test run in the container, `.git` file check, diff, commit, unlease, stop the VM if no lease is held and we started it.

The wrapper `henchmen-sandbox-test` ignores every argument. The worker sets `HENCHMEN_JOB` (path of the job context `<state_dir>/jobs/<id>.json`: the validated handoff, the work tree, the image name, the sandbox settings; nothing secret) and puts the wrapper's directory first on the claude process's `PATH` (only absolute entries, so a file in the work tree cannot shadow it). The wrapper re-validates everything in the context (the handoff, the settings, the image name, that the context sits in the state dir, and that the work tree is exactly the one the worker makes for this handoff), checks the gate once without waiting, and runs the handoff's fixed `test_command`. It works from any cwd. The model may not `Edit`/`Write` the state dir.

The docker command (from `tests/test_sandbox.py`):

```
docker --context colima-henchmen run --rm --pull never --name henchmen-sbx-<job>-<random> --network none --read-only
  --tmpfs /tmp:rw,nosuid,nodev,size=64m --cpus 1 --memory 1024m --memory-swap 1024m --pids-limit 256
  --ulimit nofile=1024:1024 --user <uid>:<gid> --cap-drop ALL --security-opt no-new-privileges
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUTF8=1 -e PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
  -e VIRTUAL_ENV=/opt/venv -e UV_PROJECT_ENVIRONMENT=/opt/venv -e UV_OFFLINE=1 -e UV_NO_SYNC=1 -e UV_CACHE_DIR=/tmp/uv-cache
  --mount type=bind,source=<work tree>,target=/work -w /work henchmen-sbx-<repo>:<lockhash> <test_command words>
```

Images: one per repo, `henchmen-sbx-<repo name>:<12 hex>`, the hash over the lock files (`lock_files`, default `uv.lock` and `pyproject.toml`) **as committed at the repo's HEAD** and the generated Dockerfile. `henchmen-sandbox build` sends `git archive` of HEAD (committed files only; never a work tree or model edits) plus that Dockerfile as the build context: `FROM <base_image>`, copy, `RUN <install>` (default `uv sync --frozen --no-install-project` into `/opt/venv`), drop the copy, `WORKDIR /work`, empty entrypoint. The build has network; runs never do. The worker never builds; when the image for the repo's current lock hash is missing the job is `blocked` with `no_sandbox_image`. The project itself is not installed in the image, so tests import it from `/work` (fine for flat layouts; a `src/` layout needs `pythonpath` in its pytest config).

VM: a dedicated Colima profile (`colima_profile`, default `henchmen`, never `default`), reached only with `docker --context <docker_context>` (default `colima-<profile>`); the user's default docker context is never changed. Started on demand with `colima start --profile <p> --cpu <cpus> --memory <memory_gb> --activate=false` (without it, colima makes the profile the user's default docker context) (bounded by `start_wait_s`), one lease file per running job in `<state_dir>/leases/` (the pid; stale ones are dropped), a marker file when we started it; stopped only when no live lease is held and the marker exists. A profile someone else started is never stopped.

Memory gate (before starting the VM, and before the worker's container run): free memory from `vm_stat` (free + inactive + speculative pages) must leave `min_free_gb` after the profile's `memory_gb` (the VM's memory counts only when it still has to start), and no profile in `busy_if_running` may be running. Unknown free memory counts as no room. It polls every `gate_poll_s` up to `gate_wait_s`, then the job fails with `sandbox_busy`. This keeps room for other night work on the same host (local models, experiments). The wrapper checks the gate once and does not wait.

Config, a `[sandbox]` table in the worker's config (unknown keys are errors; without it authority 2 is `blocked` with `no_sandbox`, fail closed):

```toml
[sandbox]
colima_bin = "/srv/bin/colima"        # absolute, required
docker_bin = "/srv/bin/docker"        # absolute, required
state_dir = "/srv/queue-state/sandbox"  # default: <[queue] state_dir>/sandbox; leases, marker, job contexts
colima_profile = "henchmen"
cpus = 2
memory_gb = 2
min_free_gb = 4
busy_if_running = ["default"]         # other colima profiles whose running state makes the gate wait
gate_wait_s = 1800
gate_poll_s = 30
start_wait_s = 300
base_image = "ghcr.io/astral-sh/uv:python3.12-bookworm-slim"
install = ["uv", "sync", "--frozen", "--no-install-project"]
lock_files = ["uv.lock", "pyproject.toml"]
container_cpus = 1
container_memory_mb = 1024
pids_limit = 256
test_timeout_s = 900
# container_user = "1000:1000"        # default: the worker's own uid:gid; root is refused
# vm_stat_bin = "/usr/bin/vm_stat"
# docker_context = "colima-henchmen"
```

Operator setup (once per host, by a human or an Air session; the worker never does this):
1. Install `colima` and the `docker` CLI. Create the profile with only the folders it needs mounted: `colima start --profile henchmen --cpu 2 --memory 2 --activate=false --mount /srv/repos:w --mount /srv/queue-state:w`, then `colima stop --profile henchmen` (the worker starts it on demand). Check `docker context ls` shows `colima-henchmen` and your default context did not change.
2. Add the `[sandbox]` table; `henchmen-sandbox --config /srv/queue.toml check /srv/repos/<repo>` (read-only; never starts the VM).
3. Build each repo's image: `henchmen-sandbox --config /srv/queue.toml build /srv/repos/<repo>` (from the committed HEAD; rebuild after the lock file changes).
4. `henchmen-sandbox --config /srv/queue.toml selftest [--repo /srv/repos/<repo>]` must print `"ok": true`: a probe snippet run exactly like a job must fail to reach the network (IP and DNS), fail to write `/`, `/etc`, `/usr`, `/opt/venv`, not be root, see no host paths or docker socket, find no credential in its environment (a canary token is put into the selftest's own environment first), be capped when it forks past `pids_limit`, and be able to write `/work`.
5. Make sure `henchmen-sandbox-test` sits next to the Python that runs `henchmen-worker` (it does when both come from the same install).

Deviations from the brief: `HENCHMEN_JOB` names a job context file (the validated handoff plus the resolved sandbox settings) rather than the queue's stored handoff, so the wrapper needs no config path and the worker also covers handoffs not stored by the queue; the Bash rule is the exact-match form `Bash(henchmen-sandbox-test)` (Claude Code documents exact matches without `:*`; this was not run against the real CLI, and the wrapper ignoring its arguments is the real guard either way); the model also lost read-only `git status/diff/log` (a host shell too, and host git reads the work tree's `.git` file); the gate does not wait inside the wrapper (a model turn's Bash call would time out); `--pull never`, `nodev`/`nosuid` on the tmpfs and a `nofile` ulimit were added; `.git` file tamper check added.

Remaining risks: Claude Code's Bash tool has its own default timeout (2 minutes, up to 10), so a long test run through the wrapper can be cut off for the model (the worker's own run is not affected); the real docker, colima and claude flags were checked against their documentation only, never run here; Colima mount ownership mapping can differ per VM type, so if `/work` is not writable as the worker's uid, set `container_user` (never root); a container escape reaches the VM and its mounts; a hostile model can still edit tests to pass, which the diff review must catch.

## Tests

`tests/test_handoff.py`, `tests/test_hosts.py`, `tests/test_queue.py`, `tests/test_queue_cli.py`, `tests/test_worker.py`, with `tests/fake_pueue.py` standing in for pueue. No test calls the real pueue or ssh. Because only the fake was used, the exact pueue v4 flags (`add --after`, `parallel -g`, `--print-task-id`) and the JSON status shape are **not yet verified against a real daemon**; do that once before relying on it.

## What is NOT built

- No batch split of a minion batch across lanes (criteria first: [batch-split-trial.md](batch-split-trial.md)).
- No state sync: a remote lane must see the same `state_dir` and `results_to` (shared or synced folder) yourself.
- No daemon start, no pueue install, no ssh key setup, no health checks of lanes.
- No cancel, retry, pause or resume command (use `pueue` directly).
- No bench-launcher job type, no `model_present` or `memory_free` dependencies, no role cards (stages 3 and 4 of the design stay open).
- No continuous priority-holder enforcement (only at submit and status).
- The worker is built (see above) but has only run against a fake `claude`, and the sandbox only against fake docker, colima and vm_stat; run `henchmen-sandbox selftest` on the real host before the first authority 2 job.

## Conflicts with the design doc

The design (section 3.4, 5.1) proposed a one-file-per-job queue and an in-repo scheduler with `needs` as dependency kinds. The brief replaced that with pueue; `needs` here is a closed capability list checked against the lane, not a dependency registry, and job dependencies use `after` only. The design put host data under `hosts.<name>.limits` with per-host `concurrency`; here concurrency is per lane. The brief wins.
