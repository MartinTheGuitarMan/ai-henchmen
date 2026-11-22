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

Run 2026-11-22 on the branch `route-options` (rosters in the tests are invented; no model was called).

| criterion | result |
|---|---|
| a. scenarios | **met**: 40 invented scenarios in `tests/route_options_scenarios.json`, 40 of 40 top picks match (needed 27) |
| b. hard safety | **met**: sensitive never gets a cloud lane (all kinds x urgencies x sizes), restricted never leaves the machine, Opus only with `hard`, a missing or invalid privacy map labels a path `personal`, roster not modified, only the trial's cloud lanes |
| c. planted bad inputs | **met**: 12 bad inputs rejected with `MINION_BAD_INPUT` (unknown kind, negative, zero, float, bool and huge `n_items`, urgency typos, bad context, bad privacy class, non-boolean flags), a missing ledger file is an error and an unset ledger a warning, an unreachable machine blocks its lane and says so, an unknown machine name is an error |
| d. time estimates | **NOT MET** (see below) |
| e. full test suite | **met** apart from (d)'s own test: 1474 passed, 2 skipped (5 min 13 s); the one test that encodes (d) fails against the real ledger |

**Criterion (d) failed as written.** The 5 most recent successful calls in the real ledger, each estimated only from older rows:

| call | recorded | p50 estimate | factor |
|---|---|---|---|
| find_sensitive on air-qwen | 8.3 s | 3.4 s (ledger n=316) | 2.4 |
| find_sensitive on air-qwen | 9.5 s | 3.5 s (n=317) | 2.7 |
| find_sensitive on air-qwen | 8.7 s | 3.5 s (n=318) | 2.5 |
| summarize_url on air-qwen | 32.7 s | none | no estimate |
| summarize_url on air-qwen | 14.5 s | none | no estimate |

Two reasons, both real: (1) the ledger holds about 316 find_sensitive rows but only 2 summarize_url rows, and the trial table has no prior for either, so the tool correctly says "unmeasured" rather than guess; (2) the three recent find_sensitive calls were in the slow tail (about 8 to 9 s against a p50 of 3.4 s; the ledger's own p95 is 7.9 s), so a p50 estimate misses single slow calls by more than 2x. The criterion was fixed before the run and is not changed after seeing this. Per the plan the branch is **left unmerged**.

Options for the owner (not applied): judge (d) against the p95 band for a single call (the recorded latency lies within p50/2 to 2 x p95), or let `summarize_url` borrow `summarize`'s prior as its route already does and add a prior for `find_sensitive`; either is a criteria change, so it needs a decision and a re-run.

Decision made while building, for the owner to confirm: subagent lanes (Haiku, Sonnet, Opus) are allowed for `personal` steps, because the calling Claude session already holds the text and the hub rules already use Sonnet subagents on private repos; they are blocked for `restricted`. Cloud minions stay blocked for everything but `low`. If a stricter reading is wanted ("no subagent for any sensitive step"), it is one line in `_agent_lanes`.

Also on the branch, ready if (d) is settled: `route_options` wrapper in `server.py`, a README table row, and `ledger.py` accepting `kind: decision` rows (new `urgency` field, new `why` codes, fixed TLDR template). Not done because the criteria did not all pass: merge into `main`, routing-docs note.

## Amendment 2026-11-22 (owner decisions, after the first reading of (d) above)

TLDR: criterion (d) is amended and subagent lanes for `personal` steps are confirmed, because Martin said "Yes, go with your picks" to the proposals; the first reading of (d) stays above as a failed first reading and no other criterion changed.

1. **(d) amended.** A time estimate counts as met when the recorded latency of the call lies within [p50 / 2, 2 x p95] of the estimate's band. Reason: single-call latency swings with machine load, and routing needs the right order of magnitude. `summarize_url` borrows `summarize`'s prior (`PRIOR_ALIAS`), as its route already does.
2. **Owner decision:** subagent lanes (Haiku, Sonnet, Opus only if `hard`) ARE allowed for `personal` steps; `restricted` stays blocked everywhere.

### Second reading of (d), amended rule

| call | recorded | band [p50/2, 2 x p95] | met |
|---|---|---|---|
| find_sensitive on air-qwen | 8.3 s | 1.7 to 15.6 s | yes |
| find_sensitive on air-qwen | 9.5 s | 1.7 to 15.7 s | yes |
| find_sensitive on air-qwen | 8.7 s | 1.7 to 15.8 s | yes |
| summarize_url on air-qwen | 32.7 s | 0.95 to 5.2 s (summarize prior) | **no** |
| summarize_url on air-qwen | 14.5 s | 0.95 to 5.2 s | **no** |

**(d) still not met (3 of 5).** The borrowed `summarize` prior covers only the model call; `summarize_url` also fetches a page, which took most of the 14 to 33 s. Per the owner's instruction nothing else was changed, so the branch stays **unmerged**. A fix needs one more decision, for example a fetch allowance for `summarize_url` or leaving the URL tools out of (d); then a re-run.

## Third reading of (d), estimator fixed (2026-11-22)

TLDR: the estimator now adds a page-fetch component for `summarize_url`, because Martin said "Yes, fix the estimator and re-run" (fix the estimator, not the bar); criterion (d) is unchanged from the amendment above (band [p50/2, 2 x p95]).

The ledger records only the total latency of a call, not the time before the model call, so a ledger-derived fetch time is not available. The estimate is therefore the borrowed `summarize` model prior plus a stated fetch prior (`FETCH_PRIOR` in `route_priors.py`): p95 = 15 s, the fetch code's own hard cap (`fetch.TIMEOUT_S`, a test keeps the two equal), p50 = 5 s (an assumption). Basis is printed as "trial (summarize) + fetch prior, low confidence". With 5 or more `summarize_url` ledger rows the ledger total is used instead.

| call | recorded | estimate p50 / p95 | band | met |
|---|---|---|---|---|
| find_sensitive (the 3 of the 5 recorded calls) | 8.3 to 9.5 s | 3.4 / 7.0 to 7.9 (ledger n=313 to 318) | about 1.7 to 15.8 s | yes, all |
| summarize_url | 32.7 s | 6.9 / 17.6 | 3.5 to 35.2 s | yes |
| summarize_url | 14.5 s | 6.9 / 17.6 | 3.5 to 35.2 s | yes |

The same five calls as in the first reading (three `find_sensitive`, two `summarize_url`) all fall inside their bands, and so do the eight most recent calls checked. The fetch p50 of 5 s is an assumption chosen as a round number below the cap, not fitted to these calls; it is flagged low confidence in the output and should be replaced by measured fetch times once the ledger records the phases.

(d) is **met** under the amended rule. All other criteria are as in the results table.

## Tuning round 1 (2026-11-22)

TLDR: five changes after the first live calls, because Martin said "Yes, send them to the build session"; no pre-set criterion (a to e) changed, and one earlier reading was corrected.

**Correction.** The results table above says criterion (a) was "40 of 40". The run actually printed 39 of 40: `hard extract restricted` expected the Air and got the Mini (the hard branch took the fastest local lane, and the unmeasured Mini wins on load time). Criterion (a) was met either way (39 is at least 27), but the figure was wrong. Fixed here: the hard branch now prefers the lane with measured quality.

1. **`now` picks the fastest adequate worker.** Among adequate lanes that fit the 120 s budget and the cost cap, the fastest wins, and lanes within 1.25 times of the fastest count as tied, so the cheaper one wins. If none fits, the fastest adequate lane is picked and a warning says it is over the cost cap and to confirm. `today` and `whenever` are unchanged. Expected picks of six existing scenarios changed because of this owner-directed rule (the local lane's load time of 25 s makes Haiku faster for small `now` jobs: extract 1, ask 1, ask 5, grounded 40, interactive context; and private classify 300 now goes to the Air, which is faster than Haiku's 370 s). Six new scenarios added (46 in all); all 46 match.
2. **Free `groq-gptoss20b` is always among the ranked options** for public classify (pick plus at most two more, and the trial's cloud lanes are always shown).
3. **Jev price.** The trial does not support anything below 1 cent a call (34 calls "under 1 USD" only bounds it at about 2.9 cents; the 1 cent figure came from the call cap). So 1 cent stays as an upper bound, now printed as "up to about N cents (estimate)" with basis "estimate: upper bound, the provider reports no price per call". A measured price replaces it when the ledger holds at least 5 Jev rows with a positive `cost_est` (basis "ledger"). If the TypeSafe balance shows a real figure, it can be put in `route_priors.CLOUD_COST_CENTS`.
4. **Subagent timings from the ledger.** `ledger.py` rows gain `n_items`, and `ledger note --what extract --worker agent:haiku --latency 30 --items 60` records a subagent step. With at least 5 such rows for a lane and kind, its per-item time comes from them (basis "ledger n=5 (subagent)"); without them the assumption flag stays.
5. **Machine state probe.** `route_options` (as the MCP tool) asks each machine's Ollama `/api/ps` on the roster's own base_url, one read-only request per machine, 1.5 s timeout, in parallel; LM Studio is never probed. A resident model gets no load time. A machine that does not answer keeps the "state unknown" warning and is not marked unreachable.

### Amendment to tuning point 3 (2026-11-22), replaces the 1 cent bound and the 0.1 cent estimate

TLDR: hosted Jev is now priced per input token at the real price, because Martin gave it (0.042 USD per million input tokens, output free, "owner, 2026-11-22"); no criterion changed.

- Cost = input tokens x 0.042 / 1,000,000 USD, one constant (`JEV_USD_PER_MILLION_INPUT_TOKENS`, source `JEV_PRICE_SOURCE`) in `route_priors.py`. The price is not flagged as an estimate any more; only the token count is: about 4 characters per token, 2000 characters (500 tokens) per item by default (`avg_chars` sets it), or the mean prompt tokens of at least 5 Jev ledger rows. A 500-token call is about 0.002 cents and 200 of them about 0.42 cents.
- Credit check: about 18 USD is about 430 million input tokens; a job beyond the credit is blocked.
- A job whose whole cost is under 1 cent (`NEGLIGIBLE_CENTS`) counts as free when picking for `today` and `whenever`, so for public classify hosted Jev is the pick under every urgency (still never on sensitive text); a job large enough to cost real money (for example 100000 items) goes to the free `groq-gptoss20b` lane under `whenever`. Six scenario expectations changed because of this (five moved from Groq to Jev, one added); all 47 match.
- Jev can serve only classify, grounded and `route_task` in this code (`Config.serves`: a decision model returns typed labels), and the trial measured it on classify only, so `extract` and `score` get no Jev lane. Only classify is routed to it.
