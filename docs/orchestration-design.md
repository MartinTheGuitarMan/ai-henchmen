# Orchestration design: hosts, role cards, a job queue and a ledger

Status: proposal, 2026-11-09. Documentation only; nothing here is built. Card numbers and trial links in the examples are illustrative, not results. Hosts in examples are `host-a` and
`host-b`; all numbers in examples are invented unless a trial doc is named.

## TL;DR

Today the roster says which models exist and the router picks them by hand-written route entries. Benches, background
jobs and roster changes are done by hand, and the jobs have failed on things a preflight would have caught (a bare
launchd `PATH`, Docker down graded as 0/N, a 9 hour polling loop, a finished job restarted by launchd, a memory
freeze on a 24 GB laptop). This design adds four things around the existing core without changing its rules:
(1) **hosts as data** (endpoint, memory, day/night limits, labels) and a **queue** that workers on any host pull
from; (2) a **role card** per worker whose measured fields are written only by bench runs and whose written fields
are human-owned; (3) **just-in-time jobs**: a job declares what it waits for (model present, memory free, sandbox
leased), is woken by events, never sleeps in its own loop, and one shared watcher polls where no event exists;
(4) a **ledger** with one row per call or job, which replaces the hand-written fit-log. Routing then uses measured
results, and escalation (minion, judge, Haiku, Sonnet, top model) is driven by code-check failures with budgets.
Security guards (privacy gate, fetch, agent isolation) stay in code and are not tunable. It ships in six stages;
every stage keeps `Roster.single` working and is useful alone. The bench launcher on branch
`claude/bench-launcher-aeab4d` becomes the first job type.

## 1. Goals and non-goals

### Goals
1. **Scalable.** Adding a machine or a model is a config entry, not code. No machine name appears in code.
2. **Adaptable.** A new model, task type, check or escalation step plugs in through a small registry. Policy is
   data. Every config has a validator and a dry-run.
3. **Measured.** Routing, thresholds and roster changes come from bench results, not from memory or hand edits.
4. **Just in time.** Nothing waits in a loop. Models load right before a step and unload right after.
5. **Accountable.** One ledger row per call or job says what ran, on what, whether the code check passed, and why.
6. **Backward compatible.** With no new config, behaviour is exactly today's single-model and roster behaviour.

### Non-goals
- No change to any design rule in `CLAUDE.md`: code validates every result, hard failures are never routed around
  (`MINION_DOWN`, `MINION_BACKEND_ERROR`, `MINION_LOAD_FAILED`), agents propose and never act, the judge verifies.
- No tunable security: the privacy gate (`router._gate`), the fetch guards, the agent isolation and the
  `gemini_agent` policy file stay in code and get no new parameters.
- No new daemon that must run for the existing tools to work. The queue and scheduler are opt-in.
- No automatic roster edits. A bench run proposes a roster change as a diff; the owner applies it.
- No model-written measured fields, ever.

### Deliberately NOT generalised yet
- **No distributed state.** Two hosts and one queue directory (or one SQLite file) on the machine that runs the
  server are enough. A shared database, leader election or a network queue wait until a third machine exists and
  the file queue is shown to be the bottleneck.
- **No cross-host model transfer, no automatic downloads.** The scheduler can say "model missing on host-b"; the
  owner fetches it.
- **No GPU or multi-accelerator scheduling.** A host has one memory pool (unified or one GPU) and one number for it.
- **No preemption.** A running step finishes or hits its deadline; the scheduler never kills a step to make room.
- **No cost optimiser across cloud providers.** Cloud workers are labelled and gated; price is a card field, not an
  objective.
- **No dependency graphs beyond a list.** A job waits on a list of dependencies. DAGs of jobs come only if a real
  job needs them.

## 2. The model in five words: host, worker, card, job, ledger

```
host      a machine endpoint with memory limits and labels            (data)
worker    a model or agent served by one runtime on one host           (roster entry, as today, plus host)
card      what is known about a worker: written + measured fields     (file per worker)
job       a step or a bench, with declared dependencies               (queue entry)
ledger    one row per call or job                                      (append-only file)
```

The **core** (router, checks, escalation) holds no machine state. State lives in three places only: the roster
(what exists), the cards (what was measured) and the ledger (what happened). Live state (what is resident, free
memory) is read from the runtime when needed (`lifecycle`), never cached across calls.

## 3. Schemas

All schemas are JSON in this document; the on-disk format stays TOML or JSON as `config.read_config_file` reads
today. Unknown keys are errors (a typo must not silently do nothing).

### 3.1 Host entry

```json
"hosts": {
  "host-a": {
    "endpoints": {"ollama": "http://127.0.0.1:11434", "lmstudio": "http://127.0.0.1:1234"},
    "memory_gb": 24,
    "limits": {
      "day":   {"window": "07:00-22:00", "max_resident_gb": 8,  "min_free_pct": 50},
      "night": {"window": "22:00-07:00", "max_resident_gb": 16, "min_free_pct": 15}
    },
    "labels": ["private", "work-session"],
    "reach": "local",
    "sandbox": false,
    "concurrency": 1
  },
  "host-b": {
    "endpoints": {"ollama": "http://host-b.lan:11434"},
    "memory_gb": 32,
    "limits": {"any": {"window": "00:00-24:00", "max_resident_gb": 24, "min_free_pct": 20}},
    "labels": ["private", "always-on"],
    "reach": "ssh:host-b",
    "sandbox": true,
    "concurrency": 1
  }
}
```

- `labels` are free strings used by policy (section 3.6). `work-session` means a person works on this machine, so
  the quiet gate applies in full. `private` means data of the `personal` class may be processed here.
- `reach` says how read-only probes get there (`local`, `ssh:<alias>`), reusing the allowlist idea of
  `lifecycle.ALLOWED`. The allowlist stays a constant in code.
- `sandbox` marks a host that can run the Docker code sandbox (`bench/sandbox.py`) and holds its lease.
- The existing `[machine]` table maps to the one host named `local`, so an old config is a one-host config.

### 3.2 Worker (roster entry, extended)

Today's model entry gains three optional keys; the rest is unchanged.

```json
"models": {
  "coder-small": {
    "backend": "ollama", "model": "example-coder:20b-q4", "kind": "fast",
    "host": "host-a",
    "card": "cards/coder-small.json",
    "manage": true, "context": 8192, "ttl_s": 300, "mem_gb": 13
  }
}
```

`host` is a key of `hosts` (default `local`). `base_url` is derived from `hosts[host].endpoints[backend]` when not
given, and the existing "non-local address needs `cloud: true`" validation still applies to the derived URL. A
cloud worker has no host; it has `cloud: true` and `key_env` as today. `settings` that work (think, token cap,
timeout) are read from the card (3.3) when the roster entry does not set them; an explicit roster value wins.

### 3.3 Role card

One file per worker, `cards/<worker>.json`. Two blocks with different owners.

```json
{
  "worker": "coder-small",
  "kind": "minion",
  "written": {
    "does": "Writes a short Python function from a spec; code is run against tests before it is accepted.",
    "why": "Beat the Sonnet-free baseline on the 25-task code set with thinking off (trial: docs/gemma-thinking-trial.md).",
    "when": {
      "task_classes": ["code.function", "code.regex"],
      "escalate_when": ["tests_fail_twice", "empty_answer", "timeout"]
    },
    "owner_notes": "Do not use for refactors across files."
  },
  "measured": {
    "written_by": "bench",
    "how": {"think": false, "max_tokens": 1536, "timeout_s": 120, "temperature": 0},
    "where": {"host": "host-a", "mem_gb": 13, "privacy_class": "local"},
    "good_at": [
      {"class": "code.function", "pass": "21/25", "rate": 0.84, "tok_s": 38, "median_s": 14}
    ],
    "bad_at": [
      {"class": "code.multi_file", "pass": "3/10", "failure": "invents helper names that are not in the spec"},
      {"class": "any", "setting": {"think": true}, "failure": "empty answer: reasoning used the token cap (11 of 25)"}
    ],
    "proof": {
      "trial": "docs/gemma-thinking-trial.md#coder-small",
      "results": "bench/results/2026-10-29-coder-small/",
      "date": "2026-10-29",
      "model_digest": "sha256:ab12...",
      "runtime": {"name": "ollama", "version": "0.12.x"},
      "criteria_file": "criteria.md (written before the run)"
    }
  },
  "status": "current"
}
```

Field rules:

| Field | Owner | Meaning |
|---|---|---|
| `does`, `why`, `when`, `owner_notes` | human | Written; the only fields a person edits. `why` must link the trial. |
| `how` | bench | Settings that worked: thinking on/off, token cap, timeout. Router uses them as defaults. |
| `where` | bench + host | Host, memory footprint (peak resident, measured), privacy class: `local` or `cloud`. |
| `good_at` / `bad_at` | bench | Per task class: pass count, rate, tokens/s, median seconds, failure mode in a few words. |
| `proof` | bench | Trial link, date, model digest, runtime name and version, criteria file. |

Rules in code:
- **Measured fields are written only by a bench run.** The card writer takes a result directory and refuses without a
  `criteria.md` that pre-dates the first result row and a `DONE` marker. A hand edit of `measured` is detected by a
  content hash stored by the writer and the card is flagged `tampered` (it is not deleted).
- **Stale flag.** `status` is recomputed at load: `stale` when the model digest or runtime version differs from
  `proof`, `unproven` when `measured` is empty. A stale card still routes (old evidence beats none) but the router
  adds `stale_card` to the ledger row, and `route_task` and the weekly report list stale cards first.
- **Privacy.** `where.privacy_class` must match the roster's `cloud` flag; the validator rejects a mismatch. The card
  never relaxes the gate: it can only add restrictions.

### 3.3.1 Worked example, a small local code model (passes)

`coder-small` ran the 25-task code set (the `bench/code_tasks.py` tasks; each answer is run in the sandbox against
hidden tests):

| Setting | Result | Note |
|---|---|---|
| `think: false`, cap 1536 | 21/25 (0.84), 38 tok/s, median 14 s | the card's `how` |
| `think: true`, cap 1536 | 14/25 non-empty, 11 empty answers | reasoning ate the cap; `bad_at` entry |

Card outcome: `good_at: code.function 21/25`, `how.think=false`, `bad_at` records the empty-answer failure with the
setting that causes it. `route_task` now sends "write a small pure function with tests" to this worker, never with
thinking on. The empty-answer check in the onboarding probe (section 11) is what finds the second row.

### 3.3.2 Worked example, a negative card (not worth routing to)

```json
{"worker": "coder-big-slow", "kind": "minion",
 "written": {"does": "Writes a Python function from a spec.", "why": "Tried because it is larger; trial recorded as a negative.",
             "when": {"task_classes": [], "escalate_when": []}},
 "measured": {"how": {"think": false, "max_tokens": 1536, "timeout_s": 300},
              "where": {"host": "host-b", "mem_gb": 22, "privacy_class": "local"},
              "good_at": [],
              "bad_at": [{"class": "code.function", "pass": "18/25", "rate": 0.72, "tok_s": 6,
                          "failure": "correct but slow: 5x the time of coder-small for 3 fewer passes"}],
              "proof": {"trial": "docs/tool-trials.md#coder-big-slow", "date": "2026-11-02"}},
 "status": "current", "routable": false}
```

`routable: false` is derived: no `good_at` row meets the policy threshold (default pass rate 0.80 and tokens/s
at least 10 for the class), so the router never picks this worker for that class. The card stays as evidence, so
nobody tries the same model again without a reason.

### 3.4 Job and dependency

A job is a queue entry. Dependencies are declared; a job never waits by itself.

```json
{
  "id": "job-2026-11-09-0007",
  "type": "bench.code",
  "args": {"worker": "coder-small", "variant": "think_off", "ids": "all"},
  "sensitive": false,
  "needs": [
    {"kind": "model_present", "host": "host-a", "model": "example-coder:20b-q4"},
    {"kind": "memory_free",   "host": "host-a", "gb": 13},
    {"kind": "sandbox_lease", "host": "host-b", "holder": "job"}
  ],
  "deadline": "2026-11-10T07:00:00",
  "budget": {"wall_s": 7200, "tokens": 400000},
  "state": "queued",
  "status_file": "bench/results/2026-11-09-coder-small/STATUS.json"
}
```

States: `queued -> ready -> running -> done | failed | expired | cancelled`. `ready` means all `needs` hold.

Dependency kinds (a registry, section 4): `model_present`, `memory_free`, `sandbox_lease`, `host_window` (day/night),
`job_done` (another job), `file_exists`, `hold_absent` (the existing hold marker). Each kind implements three
functions: `check()` (is it true now), `watch()` (return an event source or `None`), `deadline_default()`.

### 3.5 Ledger row

One JSON line per call or job, appended to the ledger file. It supersedes `calllog.record` rows (the same
no-text rule) and the hand-written fit-log.

```json
{
  "ts": 1731150000, "id": "call-0412", "kind": "call",
  "what": "summarize", "task_class": "text.summarize", "sensitive": true,
  "worker": "doc-small", "host": "host-a", "card": "current",
  "tried": ["doc-small"], "escalated_to": null,
  "check": {"passed": true, "kind": null},
  "latency_s": 6.2, "tokens": {"prompt": 1800, "completion": 210}, "tok_s": 34,
  "tldr": "Summarized a 7 KB note locally because it is private; the number/name check passed."
}
```

- `check.kind` is the `MINION_*` code of the first failed check (or `null`).
- `tldr` is generated from fields by a template for calls (never by a model, never with text from the input). A
  job's TLDR is written by its type's `describe()` and follows the hub rule: `<what was done>, because <why>; <outcome>.`
- Job rows add `type`, `job`, `waited_s`, `ran_s`, `exit`, and `status_file`.
- A **fit line** (`Minions: used X for Y`) is a query over the ledger, not a hand-written line. Calls the caller
  does through a minion are rows automatically; a step done without a minion is added with `ledger note
  --could-have <tool>` (one call, no private text).

### 3.6 Policy (data)

```json
"policy": {
  "route": {"min_pass_rate": 0.80, "min_tok_s": 10, "min_samples": 20},
  "escalation": {"failures_per_level": 2, "ladder": ["minion", "judge", "haiku", "sonnet", "top_model"]},
  "privacy": {"personal": {"may_use_labels": ["private"], "cloud": false},
              "public":   {"may_use_labels": ["*"],       "cloud": true}},
  "windows": {"day": "07:00-22:00", "night": "22:00-07:00"},
  "stale": {"on": ["model_digest", "runtime_version"]},
  "deadlines": {"wait_default_s": 3600, "watcher_poll_s": 30}
}
```

Policy values may be tuned. What policy **cannot** express: turning off the privacy gate, letting a `sensitive=true`
call reach a cloud worker, loosening a fetch guard, or giving an agent write access. Those have no key. The
validator rejects a policy that would map `personal` to a cloud worker (it is checked against `Config.cloud`, as
`router._gate` does at call time; both must agree).

## 4. Extension points: one small registry

Four interfaces, each a few lines, each registered by name in a dict; adding one does not edit the core.

```python
class TaskType:      # a kind of work a caller can submit
    name: str
    build(args) -> (task, schema)
    check(obj, source) -> None          # raises SchemaError subclasses; code, not a model
    classes: tuple[str, ...]            # task classes for cards and routing

class Check:         # a reusable code check (values, summary claims, sandbox tests)
    name: str
    run(obj, source) -> None

class Dependency:    # a thing a job may wait for
    kind: str
    check(host, **args) -> bool
    watch(host, **args) -> EventSource | None   # None = no hook; the shared watcher polls it
    deadline_default_s: int

class EscalationStep:  # one rung of the ladder
    name: str
    attempt(task, history) -> Result | SchemaError
    budget(policy) -> Budget
```

Existing code maps onto them without rewrites: `values.make_check` and `make_summary_check` become `Check`s,
`tools.py` task definitions become `TaskType`s, `judge.verify_*` and `judge.repair` are the `judge` step,
`manage.ready` is the body of the `model_present` dependency. Registration happens in one `registry.py` that
imports the built-ins; an extra module named in config (`plugins = ["mypkg.checks"]`) may add more. A plugin cannot
replace a guard: `privacy`, `fetch` and `agents.isolation` are not registry entries.

**Validator and dry-run for every config.** `henchmen config check <file>` validates hosts, workers, cards, policy
and job types with the same code that loads them, and prints every error at once (today `from_dict` raises on the
first). `henchmen config plan <file> [--task-class X]` is the dry-run: it prints, for each task class, which worker
the router would pick and why, which host, what would be loaded, and which dependencies are unmet right now. It
loads nothing and calls no model.

## 5. Queue, scheduler and just-in-time behaviour

### 5.1 The queue

A directory of one JSON file per job under the state dir (`MINION_STATE_DIR`), with atomic rename for claiming:
`queued/ -> running/<host>/ -> done/`. Any worker process on any host that can see the directory (the server's
disk, mounted or reached over the host's `reach`) pulls from it. For two hosts this is enough and has no new
server. The claim uses the same `flock` pattern as `manage._locked`.

A worker pull loop is one function: `claim(host) -> job | None`, where it asks the scheduler for the best job whose
`needs` are all true on this host. If there is none, the worker **blocks on an event** (5.3), not on a timer.

### 5.2 The scheduler

It fills free hosts from the queue within the host's memory limits. Pure function, no I/O of its own:

```
schedule(queue, hosts, residents, now, cards, ledger) -> [(job, host, plan)]
```

Rules, in order:
1. Drop jobs whose `deadline` has passed (mark `expired`, write STATUS.json).
2. For each host, the limit for `now` (day or night) gives `max_resident_gb` and `min_free_pct`. The current
   resident set comes from `lifecycle.snapshot`. The `gate` function is reused as the final check, unchanged.
3. A job fits when its model's measured `mem_gb` (card) plus the resident models it keeps fits the limit.
   One large model at a time stays a rule (`MINION_LARGE_GB`), as in `manage.load`.
4. Prefer a job whose model is already resident (no load), then jobs for the same model back to back, then the
   oldest. Jobs with a sensitive flag only go to hosts whose labels the policy allows.
5. **Warm the next model only if memory allows.** If the next queued job needs model B and host has room for A and
   B within the limit, load B while A runs; otherwise load B after A is unloaded. Never at the cost of the limit.
6. Small hot models (under `MINION_LARGE_GB`, with calls in the last hour per the ledger) stay resident; a large
   model is unloaded right after its step unless the next queued job needs it.

**Duration estimates** come from measured tokens per second (card `good_at[].tok_s`) and the job's token budget:
`est_s = load_s + tokens_in/pp_tok_s + tokens_out/tok_s`. The estimate is used for two things only: fitting a job
before a window closes (a 3 hour bench is not started at 06:00 if the day window starts at 07:00), and setting a
deadline. It is never used to cut a running step short.

### 5.3 No waiting loops: events, deadlines, one watcher

- **A job contains no sleep loop.** It states `needs`; the scheduler starts it when they hold. Job code runs
  steps, not waits. A lint in tests greps job modules for `time.sleep` and fails on it.
- **Event sources** wake the scheduler: a runtime load/unload (the code that does it posts the event), a job
  finishing (releases memory and a sandbox lease), a host window change (a timer for the next boundary, not a
  poll), a file appearing (`file_exists`, if the platform has a hook), the hold marker being removed.
- **No hook, one watcher.** Some things have no event: free memory on another host, Docker coming up, an Ollama
  server restarting. **One** shared watcher process polls all of them for all jobs (default every 30 s, from
  policy), compares with the declared `needs` of queued jobs, and posts an event when one becomes true. A job never
  polls for itself.
- **Every wait without an event has a deadline and a status file.** `wait_default_s` applies when a job gives
  none. At the deadline the job goes to `expired`, STATUS.json says which need was unmet (`memory_free host-a 13 GB:
  had 6 GB for 60 min`), and the watcher stops caring about it. This replaces the 9 hour polling loop and the
  "wait at most N minutes then exit 3" logic by one place.
- **Idempotent completion.** A finished job writes `DONE` and releases its resources; the queue entry moves to
  `done/` in the same step, so a supervisor (launchd) restart finds nothing to do. The launcher's
  `launchctl remove <label>` becomes a registered "on finish" hook of the `bench.code` job type.

### 5.4 Calls: handle, wake on completion, inline for cheap steps

- A caller submits a step and gets a **handle** (`{"job": id, "state": "queued"}`). `minion_wait(handle,
  deadline_s)` blocks on the completion event (not a poll) and returns the result or the status; the MCP tool
  returns a handle when a step is long, the answer when it is short.
- **Cheap steps run inline.** A step whose estimated duration is under a policy limit (default 10 s) and whose
  model is already resident (or small) runs in the caller's thread exactly as today; the queue is for steps that
  need a load, a window, a lease or a different host. `Roster.single` always means inline.
- **Models load right before a step and unload right after.** `manage.ready` already loads before a call; the
  addition is the unload: the scheduler unloads a large model when its last queued step is done and no other
  step names it (it already refuses to unload a model with a request in flight, `_inflight`).

## 6. Routing by measured results

`router.run` stays the executor of one route: fast models, quorum, judge only on disagreement or schema failure. What
changes is how a route is **chosen** when the roster does not pin one.

- A route entry may say `"fast": "auto"`. The router then asks the registry for workers whose card has the task
  class in `good_at`, drops those that fail the policy thresholds, host/privacy rules and `routable`, and orders
  them by pass rate, then tokens/s, then memory. The first becomes the fast model; the next are the fallback list
  (soft failures only, as today).
- Explicit route entries still win. No `auto`, no change: the old rosters behave identically.
- `route_task` (advice only, today a decision model picks one of six routes by task text) gets a **measured
  override**: after the model answers `minion_tool`, the advice also names the worker the card data selects and its
  `how` settings. The model's confidence rule (below 0.5 goes up to `top_model`) is unchanged and still decided in
  code (`decide`). The six routes and their descriptions stay; a card never makes `route_task` answer `script` or
  `ask_human`.
- A worker with no card, or only a `stale` one, is used as today; the ledger records `card: "unproven"|"stale"`.

## 7. Escalation ladder

```
minion (fast, quorum)  ->  judge (verify/repair)  ->  Haiku  ->  Sonnet  ->  top model
```

Driven by **code-check failures**, never by a model's opinion of its own answer:

- A step that fails a check (`SchemaError` and subclasses, a failed sandbox test, an empty answer) counts one
  failure at that level. **Two failures at a level move up one level** (`failures_per_level`, policy).
- Each level has a **time and token budget** from policy and the card (`est_s`, token cap). Exceeding it counts as a
  failure with kind `MINION_BUDGET` (new code). Total budget for the ladder is also capped; exhausted means the
  call returns the last failure and the ledger says `escalation_exhausted`.
- Soft failures (`MINION_RATE_LIMITED`, `MINION_BUSY`) still pass to the next model in the same level and do not
  count as failures. Hard failures (`MINION_DOWN`, `MINION_BACKEND_ERROR`, `MINION_LOAD_FAILED`) still propagate and
  **do not escalate**: a dead backend is not a reason to ask a more expensive worker, same as today.
- The first two levels already exist (`router.run`, `judge`). Haiku, Sonnet and top model are **agent-level**
  workers: they are reached by returning an `escalate` result that names the next level, because the minion server
  does not call Claude models itself and must not start to (an agent proposes; the caller applies). In the MCP tool
  result this is `{"escalate": "haiku", "reason": "MINION_NOT_IN_SOURCE x2", "attempts": [...]}`. The calling
  session decides what to do; the ledger row is closed by the caller's `ledger note`.
- A step that is `sensitive` never escalates to a cloud worker; the ladder stops at the last local level and
  returns the failure with `reason: "privacy"`. This is the existing gate applied to a longer route.

## 8. Run ledger

- File: `ledger.jsonl` in the state dir, append-only, same location logic as `MINION_LOG`. When `MINION_LOG` is
  set and no ledger is, `calllog.record` keeps writing exactly the lines it writes today (compat), and the ledger
  adds the new fields (3.5) next to them.
- Written by one function `ledger.row(...)`; rows contain no input text, no labels, no answers. The TLDR for a call
  is built from fields by a fixed template.
- Analytics fields (decided 2026-11-09): each row also carries `why` (the routing or escalation reason: route entry,
  quorum miss, check failed, budget) and `cost_est` (tokens times the worker's rate; zero for local). Minion tokens
  are counted here; tokens of calling Claude sessions are NOT seen by this repo and need a separate source.
- Query side: `ledger.jsonl` stays the append-only source of truth; a rebuildable SQLite file is derived from it for
  analytics (see stage 7; Grafana reads it). Rows stay text-free, so charting them leaks nothing private.
- Readers: `minion_report` (as today, but computed from ledger rows when present), the weekly eval (pass rates by
  worker and class, `could-have` counts, stale cards), the daily page, and the scheduler (hot-model decision).
- It replaces `~/Documents/Claude/minions-fit-log.md` hand-written lines: the closing "Minions: ..." line is
  rendered from the ledger for the task's rows. A step done outside a minion is added with one `ledger note` call
  (kind of step only), which keeps the "could have done" evidence.

## 9. The bench sandbox as a normal tool

The Docker code sandbox (`bench/sandbox.py`) exists for benches. Offer it as a normal minion-side check:

- A task type `code.function` takes a spec and a test file the **caller** supplies; a fast model writes the
  function; the check runs the tests in the sandbox. **A failed test counts as a schema failure**
  (`MINION_TEST_FAILED`, new code, subclass of `SchemaError`), so it routes exactly like `MINION_INVENTED`: the judge
  (a reasoning model) may repair once, under the same check, then the ladder moves up.
- The sandbox is a **leased resource** (dependency `sandbox_lease`): one holder at a time, released on finish or
  deadline. A held lease by a dead pid is reclaimed by the watcher after its deadline, not by a sleep loop.
- A missing sandbox (Docker down) is a **dependency failure, not a pass rate**: the job is `waiting` on
  `sandbox_lease` or `expired`, never graded as 0/N. The bug that graded "Docker down" as 0/N cannot be written
  because grading code is only reachable through a satisfied `sandbox_lease`.
- Guards stay in code: no network in the container, fixed resource limits, test files and the function under test
  are written to a temp dir the container mounts read-only. These are not parameters. This widens what a minion
  tool executes (code written by a model), so it needs Martin's explicit OK before the build (see open questions).

## 10. Bench launcher as the first job type

`scripts/bench_launcher.py` (branch `claude/bench-launcher-aeab4d`, not modified here) already does the right
things in one script. Mapping onto the job layer:

| Launcher step | Becomes |
|---|---|
| Preflight (PATH, `memory_pressure`, `ssh`, results dir, `criteria.md`, Ollama reachable, model present, sandbox) | a validator for the job type plus `model_present` and `sandbox_lease` dependencies; `set_path` is a hard-coded constant in the worker-start wrapper |
| Memory guard "wait at most 60 min, exit 3" | the `memory_free` dependency with a deadline and a status file; no wait loop in the job |
| Day/night free-percentage thresholds (50 / 15) | host `limits.day` and `limits.night` |
| Smoke test (2 tasks, empty or `finish=length` stops) | the first two steps of `bench.code`; their failures use the same codes |
| Probe with resume, `<name>-<variant>.jsonl`, append-only | unchanged; resume is "tasks already in the file are skipped" |
| Watchdog (stall 30 min, ceiling 120 min) | per-job `budget.wall_s` plus the stall check as a registered watcher condition |
| Grade under a VM lease, `unlease` always | `sandbox_lease` dependency, released in a `finally` of the job runner |
| `DONE` marker, `launchctl remove <label>` last | the job runner's idempotent completion and an `on_finish` hook |
| `STATUS.json` with state/message/time | the job's `status_file`, same shape; the launcher's exit codes 2-6 become `failed` with `exit` |

Stage 3 below moves these into the generic runner and leaves `bench_launcher.py` as a thin wrapper that
submits a job, so existing command lines keep working. The launcher's `--dry-run` becomes `config plan` for a job.

At the end of a `bench.code` job the **card writer** runs (section 3.3) and the job prints a proposed roster diff
(`henchmen roster propose`), which the owner applies. This replaces hand-turning results into roster changes.

## 11. Onboarding probe: how a new model gets its card

`henchmen onboard <worker>` is a job type that writes the card's measured block:

1. **Present and loadable** (dependency checks; a clear failure, not a score).
2. **Code set**: the 25 code tasks, thinking off, then thinking on, in the sandbox. Output: pass count, tok/s,
   median seconds, peak resident memory (read from the runtime, not guessed).
3. **Empty-answer check**: count empty or length-truncated answers per setting; any setting with more than 10 % empty
   goes to `bad_at` and cannot become `how`.
4. **Invented-entity test**: the existing invented-entity cases (the hippo false-premise test for `knowledge`, the
   values check for `extract`): a model that invents a value not in the source gets that failure mode recorded.
5. **Result**: card written with `proof` (digest, runtime version, date), plus a proposed roster entry with the
   best `how`. A model that fails the thresholds still gets a negative card (3.3.2).

Pass criteria are written first in `criteria.md`, as the repo already requires of trials; the card links it.
Onboarding is the only thing that creates a card's measured block, along with re-bench jobs when a card is stale.

## 12. How each existing module changes

| Module | Change | Reuse |
|---|---|---|
| `config.py` | Add `Host`, `Policy`, `Card` loaders; `hosts` table; `host`/`card` keys on a model; `"auto"` route; aggregated validator (`check_all`). `[machine]` maps to host `local`. `Roster.single` and `TRIAL_FALLBACK` untouched. | All existing validation; `_is_local_host` still guards derived URLs. |
| `router.py` | `run()` executes a route as now. New: route selection for `"auto"` (calls `cards`), a ladder wrapper `escalate.run()` around it, ledger row on exit. `_gate` is untouched and still called first. | Quorum, shortcut, failover, judge calls as is. |
| `lifecycle.py` | Per-host probes: `snapshot(host)` via `reach`; the `gate` function takes limits from the host window. Stays read-only. `ALLOWED` stays a constant. | Parsers, `gate`, `in_window`, `read_hold`. |
| `manage.py` | `ready()` becomes the body of the `model_present` dependency; adds unload-after-step and warm-next; `_inflight` and the lock stay. Loads still go through the gate. | `load`, `unload`, `_locked`, `run_action` allowlist. |
| `ratelimit.py` | Becomes one input to scheduling: `used(cfg)` and `retry_after` tell the scheduler when a cloud worker is free (no polling). Counters stay in-process; a host-wide counter is not needed yet. | All. |
| `calllog.py` | Superseded by `ledger.py`; `calllog.record` stays as a thin writer of the old format while `MINION_LOG` is set (compat), then is removed in a later release. `report()` reads both. | Row fields, `_tokens`, `SAVING_METHOD`. |
| `judge.py` | Unchanged. Registered as the `judge` escalation step; a `code.function` repair is a new `repair` prompt, same `reasoning.run` path and same check. | All. |
| `route_task.py` | Keeps six routes and the "doubt goes up" rule in code. Adds the measured-worker suffix to `minion_tool` advice; `decide()` is unchanged. | `check_route`, `decide`, gate usage. |
| `server.py` | Thin wrappers for `minion_submit`, `minion_wait`, `ledger_note`, `config_check`, `config_plan`. Existing tools unchanged. | Wrapper pattern. |
| `errors.py` | New codes: `MINION_BUDGET`, `MINION_TEST_FAILED`, `MINION_DEP_UNMET` (a job's need not met by deadline), `MINION_CARD_STALE` (warning, not raised). Each gets a README entry. | Class pattern. |
| New: `registry.py`, `cards.py`, `ledger.py`, `queue.py`, `scheduler.py`, `watcher.py` | The new pieces; each small. | -- |

## 13. Staged migration

Every stage is shippable on its own, adds no required config, and keeps `Roster.single` and old rosters working.
Each stage lands with tests against the fake backend, then a trial with criteria written first where it changes
behaviour.

1. **Ledger.** `ledger.py`, the row schema, `calllog.record` writes both. `minion_report` reads ledger rows when
   present. `ledger note` for steps done without a minion. *Gain: hand-written fit-log retires. Risk: none for calls.*
2. **Hosts as data and validator.** `hosts` table, `host` key, `config check`, `config plan`. The `[machine]` table
   maps to host `local`. No new behaviour: only the validator and the dry-run. *Gain: a config error is found before
   a job runs.*
3. **Job runner with dependencies.** `registry.py`, `Dependency` kinds, one-file queue, the shared watcher, the
   `bench.code` job type. `bench_launcher.py` becomes a thin submitter; its tests are kept. Inline calls are
   unchanged. *Gain: the five failures from the day of benches cannot recur by construction.*
4. **Role cards and card writer.** `cards.py`, `onboard` job, stale detection, the roster diff proposal. Routing
   still explicit. *Gain: measured evidence in one place.*
5. **Measured routing and escalation.** `"fast": "auto"`, `route_task` suffix, the ladder with budgets,
   `MINION_BUDGET`. Explicit routes unchanged. Needs a trial: auto route versus the hand route on the existing
   scored sets, criteria first.
6. **Sandbox tool.** `code.function` with `MINION_TEST_FAILED`. Needs Martin's OK for the widening first, then its
   own eval (scored set on invented tasks, the invented-entity test, a planted bad output the check must catch).

7. **Analytics (Grafana first, decided 2026-11-09).** A rebuildable SQLite index derived from the ledger, and a
   Grafana dashboard on the always-on host reading it through the SQLite data source. Panels: who (caller and
   worker), what (task class), why, where (host and model), when, how (settings and check result), tokens, and jobs
   (state, wait and run time). An example dashboard JSON on invented data is public; the real dashboards live in
   the private config. The static HTML page is dropped as a first step and can be added later from the same
   index if needed. *Gain: usage, failures and idle gaps visible at a glance. Risk: none for calls; it only
   reads the ledger.*

Order is by value and risk: 1-3 fix what failed this week without touching routing; 4-5 change routing only after
evidence exists; 6 widens capability and waits for a decision; 7 only reads the ledger and can start after stage 1.

## 14. Risks

- **Over-building.** Six new modules for two machines. Mitigation: each stage is useful alone and stage 3 is the
  only large one; stages 4-6 can be dropped without harm to 1-3.
- **A card becomes the new hand-edited roster.** If people edit `measured` to "fix" routing, evidence is lost.
  Mitigation: content hash, `tampered` flag, a writer that refuses without criteria and a `DONE` marker.
- **Stale cards route anyway.** Chosen on purpose (old evidence beats none) but it can hide a regressed model.
  Mitigation: ledger shows `card: stale`; weekly report lists them; policy may set `stale: refuse`.
- **The file queue's locking over a network disk** can misbehave. Mitigation: the queue lives on one host's local
  disk; other hosts reach it through the host's `reach`, not through a shared mount, until a third machine exists.
- **The watcher becomes a single point of failure.** If it dies, event-less waits stall until their deadline.
  Mitigation: deadlines are enforced at claim time as well, and `config plan` reports a stopped watcher.
- **Unloading right after a step costs time** (load seconds per step). Mitigation: unload only large models; keep
  small hot ones; keep a model if the next queued step names it.
- **Sandbox widening.** Code from a model runs in a container; one escape matters. Mitigation: stage 6 is gated on
  Martin; container limits are code constants; no network; read-only mounts.
- **Policy drift between `Config.cloud`, host labels and policy privacy map.** Two places could disagree.
  Mitigation: the validator rejects any combination that lets a `personal` class reach a cloud worker, and
  `router._gate` remains the call-time authority.
- **Ladder leaks private text upward.** `sensitive=true` stops at the last local level (section 7). The ledger holds
  no text. Haiku/Sonnet/top model are reached by the caller, who already holds the text.

## 15. Open questions for Martin

**Decided by Martin, 2026-11-09 ("Yes, as proposed"):** (2) the queue lives on the always-on host; (3) schema,
validator and examples are public, the real cards and dashboards stay in the private config; (4) the sandbox tool is
approved in principle, with the `CLAUDE.md` widening note and its own eval before it ships (stage 6); (5) the server
only returns `escalate`, agents propose only. Question 1 is settled for analytics: keep `ledger.jsonl` as the
source and derive a SQLite index for queries. The questions below keep their original numbers; 2-5 are closed.


1. **Queue storage:** one-file-per-job directory (proposed) or a single SQLite file? SQLite gives atomic claims and
   queries for free but is a binary state file; the directory is greppable.
2. **Where the queue lives:** on host-b (always-on) with host-a reaching it over its `reach`, or on whichever host
   runs the server? Proposed: host-b.
3. **Cards in the public repo or private?** Cards contain measured results for named models and a host name label.
   Proposed: schema, validator and examples public; the real `cards/` directory in the private config, with only the
   model digest and rates. Is a card with a generic host label (`host-a`) acceptable to publish?
4. **Sandbox as a tool (stage 6):** do you approve widening minions to run model-written code in the sandbox? It
   needs the same explicit widening note in `CLAUDE.md` that `summarize_url` and `commit_message_staged` got.
5. **Haiku/Sonnet/top model levels:** the server only returns `escalate`; the calling session acts. Is that the
   boundary you want, or should an agent (like `gemini_agent`) be allowed to run the Haiku level itself? Proposed:
   no, agents propose only.
6. **Policy thresholds:** defaults of pass rate 0.80, tokens/s 10, 20 samples for routing, two failures per level.
   Fine as a starting point, or do you want different numbers fixed before the first trial?
7. **Inline threshold:** 10 s estimated duration and resident model as the line between inline and queued. OK?
8. **Day window on the laptop:** the launcher uses 50 % free by day, 15 % at night with night 22:00-07:00. The card
   and host entries copy those. Confirm or give new values.
9. **Stale policy:** `route anyway and flag` (proposed) or `refuse until re-benched` for private-class work?
10. **Ledger retention:** keep forever (proposed, rows are small and text-free) or rotate monthly?
11. **Naming:** `henchmen` as the CLI name for `config check/plan`, `onboard`, `roster propose`, or keep it under
    the existing `ai-henchmen` entry point?

## Appendix: what stays exactly as it is

- `router._gate`, the `sensitive` default, `PrivacyRefused`.
- `engine.run`/`reasoning.run` validation, `values.make_check`, `make_summary_check`, the `<data>` wrapping.
- `fetch.py` guards, `gitdiff.py` guards, `agents/` isolation and `gemini-agent.toml`.
- Hard failures propagate; soft failures only move within a level.
- Without a config file or `MINION_ROSTER`, `Roster.single(Config.from_env())` builds the same routes it does today.
