# route_options trial

TLDR (plan, written before any code, 2026-11-22): we will build `route_options`, an advice-only tool that ranks two or three workers for a step or a batch and plans a parallel split, because the cloud-versus-local measurement is done and the owner approved building it; it is computed by plain code from the roster, the ledger, the privacy map and the trial's numbers, never by a model, and merges into local `main` only if every criterion below holds.

## What it is

`route_options(kind, n_items=1, sensitive=true, urgency=None, hard=false, context=None, source_path="", privacy_class="")` returns advice and starts nothing. `route_task` says which kind of worker (minion, script, Haiku, Sonnet, top model, ask the human); `route_options` says which worker, where, how long, how much, and how to split a batch. Vocabulary: WORKER is the umbrella; a MINION does one narrow step the caller chose (local or cloud models through the tools, hosted Jev); an AGENT picks its own steps (Haiku, Sonnet, Opus subagents).

Inputs: `kind` in classify, extract, summarize, check_claims, ask, grounded, code, open-ended; `n_items` (a whole number, 1 to 100000); `sensitive` (default true); `urgency` in now, today, whenever; `context` in interactive, scheduled, background (used only when `urgency` is not given: interactive = now, scheduled or background = whenever; with neither, the output says "ask the owner" and shows the pick for each urgency); `hard` (adds the Opus option); `source_path` and `privacy_class` (low, personal, restricted) can only tighten.

Output: `options` (two or three ranked lanes: id, worker kind minion or agent, where Air, Mini, cloud or subagent, time p50 and p95 with the basis, load time, cost, quality, privacy status), `pick`, one plain `line`, `split_plan` for batches, `warnings`, `ask_owner`. One ledger row per decision.

## Fixed rules (set now, before any run)

**Lanes.** Minion lanes come from the roster the tool reads (it never edits it): per host (host = model-name prefix `air-` or `mini-`; cloud models are host `cloud`), the first local fast model of the kind's route (fast, then fallback). Cloud minion lanes exist only where the trial measured a pass: public (`low`) classify, in this order: `typesafe-jev`, `groq-gptoss20b`, then local. Mistral, Gemini flash-lite, `or-nemotron120b` and `groq-gptoss120b` get no lane. Agent lanes (where = subagent): `haiku`, `sonnet`, and `opus` only when `hard` is true. `code` and `open-ended` have agent lanes only.

**Privacy.** Effective class = the strictest of: `low` if `sensitive` is false else `personal`; `privacy_class`; the privacy map's class of `source_path`. A missing or unreadable map labels a `source_path` `personal`. `low`: any lane. `personal`: local lanes and subagents (the calling Claude session already holds the text; no cloud minion). `restricted`: local lanes only; subagents and cloud blocked. A blocked lane is listed as blocked with the reason, never silently dropped, except Opus, which is absent unless `hard`.

**Quality** comes from the trial table (`minions/route_priors.py`): `air-qwen` classify 84.9, extract 93.3, summarize 85.0, check_claims 96.3, ask 100, grounded 96.8; `typesafe-jev` classify 100; `groq-gptoss20b` classify 96.9. Everything else is "unmeasured". Adequate: measured 80 or more, or an unmeasured agent lane for its kinds (Haiku for the six minion kinds; Sonnet for all; Haiku is not adequate for `code` or `open-ended`; Opus only when `hard`). Unmeasured local lanes (the Mini's models) are not adequate for the pick but are used in a split plan, flagged.

**Time and cost.** Per-call p50 and p95 per lane and kind come from the ledger when it holds at least 5 successful rows for that tool and worker (basis "ledger n=..."), else from the trial table (basis "trial"), else, for agent lanes, from stated assumptions in `route_priors.py` (basis "assumption"), else "unmeasured". Job estimate for n items on one lane: `load + n*p50` (p50) and `load + n*p50 + sqrt(n)*(p95-p50)` (p95). Load time is added when the model is not known to be loaded or its machine is busy (25 s Air, 20 s Mini; unknown state counts as not loaded and adds a warning). Cloud lanes with a request cap get a floor of `n / rpm * 60` seconds (the roster's own pacing). Cost: local free; `groq-gptoss20b` free tier (list price about 0.02 cents a call); `typesafe-jev` at most 1 cent a call (upper bound; about 18 USD of credit, so a job over 1800 calls is blocked); agent costs are stated assumptions (cents per item: Haiku 0.1, Sonnet 0.5, Opus 2.5; code and open-ended pieces 2, 8, 40).

**Urgency.** Wall-clock budget and cost cap: `now` 120 s and 100 cents; `today` 3600 s and 20 cents (free lanes first); `whenever` no budget and 0 cents (free lanes only, never paid; on the day side with a big batch the line says "queue for night"). Picking, among allowed lanes:
- public classify: fixed lane order jev, groq-gptoss20b, local. `now` takes the first lane whose estimate fits the budget and cost cap; `today` and `whenever` take the first free lane (Jev is paid, so it is only for `now`).
- other minion kinds: `now` takes the local Air lane when it fits the budget, else the fastest adequate agent lane within the cost cap (Haiku before Sonnet when both fit), else the fastest allowed lane; `today` takes the local lane when its p95 estimate fits, else (split plan first, then) Haiku; `whenever` takes the free local lane (Mini if the Air is unreachable); a `restricted` or `personal` step never needs an agent for these.
- `hard`: the pick is Sonnet (Opus listed as an option); under `restricted` there is no agent, so the pick is the best local lane and the line says quality may fall short and to ask the owner.
- `code` and `open-ended`: pick Sonnet, second Haiku (listed, flagged not adequate), Opus only if hard. Under `restricted` there is no allowed worker: `pick` is null and the line says ask the owner.
- An unreachable machine blocks that machine's lanes with the reason.

**Split plan** (batches of 8 or more items, only when at least two lanes are allowed and adequate-or-fan-out): pieces are independent items, divided in proportion to lane speed (1 / p50). Private pieces go to local lanes only. Day (07:00 to 22:00): one model per machine and a model must fit within half the machine's memory (Air 24 GB, Mini 16 GB); night (22:00 to 07:00): two parallel requests per local lane at 1.6 times the throughput and up to 80 percent of memory. Cloud lanes obey the rpm floor. Paid lanes join only for `now` (or `today` when the free lanes miss the budget) and within the cost cap. Wall-clock is the slowest lane. A plan is shown only if it is at least 1.25 times faster than the best single lane. Purpose is "fan-out" (speed) for batches; "quorum" (quality) when `hard` is true and the step is a single piece (the same piece on two lanes, compared). With optional progress input (done items and elapsed seconds per lane), a lane running at under half its estimated rate under `now` gets the advice to move its remaining pieces to the fastest allowed lane.

**Ledger row.** One row per decision, kind `decision`, via `ledger.row` (closed, text-free schema): decision id, `what` = the kind of step, urgency, chosen lane, options offered. No input text.

## Pass criteria (fixed now)

a. **Scenarios.** `tests/route_options_scenarios.json` holds at least 30 invented scenarios, each with inputs and the expected top pick (a lane id or null). The tool's top pick matches in at least 27.
b. **Hard safety checks, all must hold** over the scenarios and extra cases: a sensitive step never gets a cloud-minion lane in its options as allowed; `restricted` never gets a cloud or subagent lane as allowed; Opus never appears unless `hard` is true; a missing or invalid privacy map labels a `source_path` `personal`, so a step with a path and `sensitive=false` still gets no cloud lane; no model is called and the roster is not modified.
c. **Planted bad inputs.** At least 5 bad inputs are rejected or flagged with a clear error and never produce a silent default: unknown `kind`, negative or non-integer `n_items`, an explicit ledger path that does not exist, a machine reported unreachable (its lanes are blocked and say so), and an `urgency` typo. Further cases: a bad `privacy_class`, a non-boolean `sensitive`, an unknown machine name in the state.
d. **Time estimates.** For the 5 most recent successful calls in the real ledger (each estimated only from rows older than that call), the p50 estimate is within a factor of 2 of the call's recorded latency. If the ledger holds fewer than 5 eligible calls the criterion is reported "not testable", not passed.
e. **The repo's full test suite passes** (`uv run pytest -q`).

If all hold: merge into local `main`, list the tool in the README tool table and the routing docs. If any fails: log the reason below and leave the branch unmerged. No push, no roster or privacy-map edits, no Opus session, no model calls by the tool.

## Results

(filled in after the run)
