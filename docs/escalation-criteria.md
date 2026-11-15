# Escalation ladder: pass criteria (fixed before the build)

Scope: `docs/orchestration-design.md` section 7, minimum slice. The minion server counts code-check failures per
level and returns an `escalate` result that names the next level; the calling session applies it. The server never
calls a Claude model. Written 2026-11-15, before any ladder code exists. Changes after this point go in the
Amendments section at the end, with a date and a reason, never as an edit of the text above.

## What is being built

- `minions/ladder.py`: policy, failure counting, budgets, the `escalate` result, ledger rows per rung.
- Opt-in. With no `MINION_ESCALATION` policy set, every tool behaves exactly as today (same calls, same errors).
- Applied to the single-call tools whose result goes straight back to the caller: `classify`, `extract`,
  `summarize`, `tag`, `translate`, `score`. Batch, chunked and composite tools (and `summarize_url`) run with the
  ladder suspended, so they never see an `escalate` dict inside a result.
- Levels on the server: `minion` (fast route, judge off) and `judge` (the route with its judge). Levels above are
  agent-level: `haiku`, `sonnet`, `top_model`. The ladder order comes from policy
  (`["minion","judge","haiku","sonnet","top_model"]` by default). The judge level is skipped when the route has
  no usable judge (none configured, or cloud and the call is sensitive).

## Rules the code must satisfy

1. **Counted failures** are only code-check failures: `SchemaError` and its subclasses, an empty answer (new
   check: a result whose values are all empty), `NoQuorum` (the vote check failed), and `MINION_BUDGET`. Nothing
   a model says about its own answer counts.
2. **Two failures at a level move up one** (`failures_per_level`, policy, default 2, integer 1 to 5).
3. **Result shape** when the ladder runs out of local levels and the step is not sensitive:
   `{"escalate": "haiku"|"sonnet"|"top_model", "reason": "<MINION_CODE> x<n>", "attempts": [{"level","error"}...]}`.
   Exactly these keys. No model output, no input text, no label, no answer anywhere in it.
4. **Soft failures** (`MINION_RATE_LIMITED`, `MINION_BUSY`) are never counted and never escalate. They keep their
   current handling (next model on the same level; if all are skipped the error is raised as today).
5. **Hard failures** (`MINION_DOWN`, `MINION_BACKEND_ERROR`, `MINION_LOAD_FAILED`) and caller errors
   (`MINION_BAD_INPUT`, `MINION_BAD_CONFIG`, `MINION_PRIVACY`) propagate at once, are not counted, and do not
   escalate.
6. **Privacy.** A `sensitive` step never gets an `escalate` result to a cloud level. The ladder stops at the last
   local level and raises the last failure with `[ladder: privacy]` appended to its message; the error code is
   unchanged.
7. **Budgets.** Each level has a time (seconds) and token budget (policy, with defaults); the ladder has a total cap.
   Before an attempt, a level whose usage is at or over its budget counts one `MINION_BUDGET` failure without
   calling a model. A total cap reached ends the ladder: the last failure is raised with `[ladder:
   escalation_exhausted]` and no `escalate` result is returned. An attempt that passes its code check is accepted
   even if it overshot the budget (throwing away a checked answer only adds cost).
8. **Ledger.** Every rung writes one text-free row through `ledger.row()` (closed schema; new key `rung`, new `why`
   values `budget`, `escalated`, `privacy_stop`, `escalation_exhausted`). Terminal rows say why the ladder stopped.
   The TLDR stays template-built.
9. **No change** to routing, the roster, the privacy gate, or any default behaviour. New error code
   `MINION_BUDGET` gets a class and a README entry.
10. **Caller convention** is documented in `skills/escalate/SKILL.md`: how to apply an `escalate` result, what the
    subagent brief may contain (the step and the error codes of the failed attempts only), the one-line notice, and
    that a sensitive step never goes to a cloud model.

## Pass bar (all must hold)

A. **Scored set.** A fixed set of at least 24 scenarios on invented data, in `tests/test_ladder.py`, each a scripted
   sequence of attempt outcomes per level with an expected final result (answer at level X, `escalate` to Y with
   reason Z, privacy stop, exhausted, or propagate). Covers: all-pass, one failure then pass, two failures then up,
   judge level skipped, soft failure mid-ladder, each hard failure, sensitive stop, per-level budget, total cap,
   mixed error codes, `failures_per_level` 1 and 3, a custom ladder. **100% must match** (deterministic code, so no
   tolerance), and **0** results that carry an answer after a counted failure at the final level.
B. **Invented-entity (hippo) test.** `extract` on a source that contains no value for a required field, against a
   backend that always invents one: the caller never receives the invented value; it receives an `escalate` result
   (or, if sensitive, the failure), and the invented string appears nowhere in the result or in a ledger row.
C. **Planted bad output is caught by code.** Planted replies (invented value, empty answer, summary with an invented
   number, over-long summary, schema-invalid JSON, a label outside the enum) each count as exactly one failure and
   never reach the caller as an answer.
D. **No text leaks.** With planted secret strings in the input text and in the backend's replies, none appears in
   the `escalate` result, in any ledger row, or in the raised error message beyond what the check codes already
   include today. `ledger.row()` still refuses an unknown key or a free-text value for the new field.
E. **End to end.** One test with a fake always-failing minion (fake backend, extract tool, a roster with a judge)
   proves the ladder climbs exactly as configured: `failures_per_level` attempts on `minion`, the same on `judge`,
   then `escalate: haiku`; the backend sees exactly the expected number of requests; the ledger shows one row per
   rung in order. A second run with `sensitive=false` is not needed for the model path (cloud levels are the
   caller's); a sensitive run stops with `[ladder: privacy]`.
F. **Unchanged default.** The existing suite passes with no `MINION_ESCALATION` set, and a test shows a failing
   call there raises the same error as before.
G. **Policy validation.** Bad policies (unknown level, `failures_per_level` out of range, negative budget, a
   ladder that puts a cloud level before a local one, a key that tries to switch the privacy gate off) raise
   `MINION_BAD_CONFIG`.

Not in scope: the caller session's own behaviour (a skill is text, not tested here), a live model run, routing
changes, per-card budgets from the registry (policy-level budgets only, for now).

## Amendments

### 2026-11-15, after the Opus review (branch review, three defects)

- **Rule 1 (counted failures), empty answer.** An empty answer counts only where empty is not a valid answer. `tag`
  (no label applies) and `extract` with no required field are exempt, because the tools define empty as a legitimate
  result. Reason: the first build turned valid empty answers into failures and climbed the ladder for nothing.
- **Validation (new, extends G).** A ladder with no local level (`minion` or `judge`) is refused with
  `MINION_BAD_CONFIG`. At run time, if no local level can run (a judge-only ladder on a route without a judge), the
  ladder ends with `escalation_exhausted` and never returns `escalate`: nothing was checked, so there is nothing to
  escalate on. `MINION_BUDGET` reaches a tool caller only in that case, marked `[ladder: escalation_exhausted]`.
- **Rule 3 (result shape), mixed error codes.** `reason` is the code of the *last* counted failure plus the number of
  counted failures at the last local level (`MINION_EMPTY x2`); `attempts` lists every attempt with its own code, so
  mixed codes stay visible there. Decided, not changed.
- **Caller convention (rule 10).** A sensitive step is never done by a cloud Claude session either: stop and tell the
  human, or retry the minion call locally. The do-not-escalate list also names `MINION_BAD_CONFIG` and `MINION_PRIVACY`.
- **Tightened tests.** E now asserts the exact judge request count (4: two judge attempts, each a reasoning call plus
  its one internal retry). F compares the error message with the one main produces for the same call. Added: planted
  secret in a sensitive error message, `summarize_url` and `tag_batch` under a policy.

