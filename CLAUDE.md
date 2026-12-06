# ai-henchmen

Formerly mcp-minions. Two kinds of worker, told apart by who decides what happens next: **minions** (`minions/`) do one bounded step the caller chose and code checks the output; **agents** (`agents/`) pick their own steps and may only propose. Chain of command: human, agents, minions. Keep the two apart in code, docs and the tool list.

The minion side is an MCP server that gives narrow jobs (classify, extract, summarize) to small local models through Ollama or LM Studio, forces schema-constrained JSON, and **validates every result in code** before returning it. v0.2 adds an optional roster: several fast models, a classify quorum, and a reasoning judge. Public repo, MIT license.

## Layout
- `minions/server.py`: the MCP tools, thin wrappers only.
- `minions/tools.py`: input checks and task definitions (`classify`, `extract`, `summarize`, `read_text_file`).
- `minions/router.py`: per-tool routing. Fast models first (classify polls several for a quorum), the judge only on disagreement or schema failure.
- `minions/engine.py`: the fast path. Builds the prompt, calls the backend with a schema, parses and validates the reply.
- `minions/reasoning.py`: the reasoning path (no constrained decoding). Strips the think block, extracts the JSON, validates, allows exactly one retry.
- `minions/values.py`: extract's value check. Required values must be non-empty and found in the source (light normalisation of case, accents, punctuation, numbers and dates); optional ones not found are listed in `_unverified`. Also summarize's content check (`make_summary_check`): numbers, dates and capitalised names in a summary must occur in the source, and `max_words` is enforced with a 10% tolerance.
- `minions/ledger.py`: the run ledger (stage 1 of `docs/orchestration-design.md`). `ledger.row()` is the only writer; it validates a closed schema with no free text (identifier-only strings, TLDR from a fixed template). `calllog.record` writes its old line unchanged and then a ledger row. Do not add a field that can carry text, and do not let a caller supply a TLDR.
- `minions/route_options.py` (+ `route_priors.py`): `route_options`, advice only like `route_task`: ranks two or three workers (minion or agent; Air, Mini, cloud, subagent) with time, cost, quality and privacy status, and plans a parallel split. Plain code from the roster, ledger, privacy map and the cloud-versus-local trial numbers; no model, never edits the roster; cloud lanes only where the trial passed; Opus only with `hard`. Rules and criteria: `docs/route-options-trial.md`.
- `minions/gitdiff.py`: reads a commit range's added lines and commit messages for `scan_diff` (fixed git argument lists, checked refs, size caps, binary files skipped).
- `minions/fetch.py`: fetches one public page for `summarize_url` and holds all of its guards (address checks, pinning, redirects, caps, text extraction).
- `minions/judge.py`: the judge. It *verifies* proposals (confirm or correct) and repairs schema failures. It does not redo the task from scratch.
- `minions/backends.py`: HTTP clients for LM Studio (OpenAI-compatible) and Ollama (compatible or native `/api/chat`).
- `minions/config.py`: `Config` (one model endpoint), `Roster` and `Route`. Single-model setup from `MINION_*` env vars, roster from `MINION_ROSTER` (inline JSON or a file path).
- `minions/errors.py`: error classes, each with a stable code.
- `agents/gemini_cli.py`: the `gemini_agent` tool. Runs Gemini CLI headless in a throwaway clone (`agents/isolation.py`), parses `-o json`, returns a patch. `agents/policies/gemini-agent.toml` is the CLI policy; `agents/prompts/` holds the role prompts; `agents/config.py` reads `~/.config/minions/agents.json`. Tests: `tests/test_agents.py` with `tests/fake_gemini.py`, never the real CLI.
- `orchestra/`: stage 3 of the design, trimmed. `handoff.py` (closed handoff and result forms, authority ladder: 3 is refused, 2 needs a `<lane>/<topic>` branch, code results need diff and tests), `hosts.py` (hosts, lanes, windows, priority holder, `plan`), `queue.py` (thin adapter over pueue: fixed argv, no shell, `-c` from config, one ledger row per job), `cli.py` (`henchmen-queue`). Touches no existing tool and no guard. Tests use `tests/fake_pueue.py`, never the real pueue or ssh. Doc: `docs/queue-and-handoffs.md`; next-step criteria: `docs/batch-split-trial.md`.
- `tests/`: unit tests against `fake_backend.py` (`test_tools.py`, `test_v02.py`). `scripts/smoke.py` and `scripts/live_v02.py`: checks against live backends.

- `scripts/bench_launcher.py`: runs a code-bench probe + sandbox grading as one safe background job (preflight, memory guard, smoke test, resume, watchdog, VM lease, self-removing launchd label). Use it instead of ad-hoc shell scripts for bench runs; see `docs/bench-launcher.md`. Tests: `tests/test_bench_launcher.py` (fakes only).

## Commands
```bash
uv sync                                   # keep uv.lock in sync with pyproject.toml
uv run pytest -q                          # unit tests, fake backend, no model needed
MINION_BACKEND=ollama MINION_MODEL=<model> uv run ai-henchmen     # run the server, single model (`mcp-minions` still works)
uv run python scripts/smoke.py ollama <model> --repeat 5          # live backend and a loaded model required
uv run henchmen-agent gemini --repo <path> --test "python -m pytest -q" "<task>"   # agent, needs the real Gemini CLI
```
`scripts/live_v02.py` needs real backends: `demo` runs a quorum with a judge, `down` requires Ollama to be stopped and checks that `MINION_DOWN` is raised and nothing falls back.

## Design rules (do not break these)
- **A schema-valid extract is not yet an answer.** `values.make_check` runs on every fast reply and on the judge's repair; do not loosen it into fuzzy matching that would let invented values through. The same goes for `values.make_summary_check` on summaries.
- **Never trust a model to follow the schema.** Fast-model replies are parsed and checked with `jsonschema` in `engine.run`. Reasoning-model replies are checked in `reasoning.run`. Invalid output is an error, never a guess.
- **Hard failures are never routed around.** `MINION_DOWN`, `MINION_BACKEND_ERROR` and `MINION_LOAD_FAILED` from any model propagate. The soft failures are `MINION_RATE_LIMITED` and `MINION_BUSY` (the quiet gate refused a managed model; nothing was tried): the route passes to the next model in its fallback list, a quorum skips that voter, and if all are skipped the last such error is raised (`router.SOFT`). The judge must not mask them, and no route may silently switch to another model or a canned answer.
- **The judge runs only on disagreement or schema failure, and it verifies.** It is not a second opinion on every call. With no judge configured, a missed quorum raises `MINION_NO_QUORUM`.
- **Stable error codes** live in `errors.py`: `MINION_DOWN`, `MINION_BACKEND_ERROR`, `MINION_SCHEMA`, `MINION_NO_QUORUM`, `MINION_BAD_INPUT`, `MINION_BAD_CONFIG`, plus `MINION_PRIVACY`, `MINION_RATE_LIMITED`, `MINION_BUSY`, `MINION_LOAD_FAILED`, and the value-check codes `MINION_EMPTY`, `MINION_NOT_IN_SOURCE`, `MINION_INVENTED` (summarize; a `NotInSource`) and `MINION_TOO_LONG` (subclasses of `SchemaError`, so they route as schema failures). `MINION_REFUSED_ADDRESS` (summarize_url refused a local, private or internal address). A new failure mode gets a new class and code, plus a README entry.
- **Input is untrusted.** Text is wrapped in `<data>` tags, a closing `</data>` inside the text is neutralised, and the prompts tell the model not to follow instructions in the data. Keep `temperature` at 0.
- **Without `MINION_ROSTER` the single-model behaviour must stay unchanged** (`Roster.single`).
- **The `*_file` tools can read any UTF-8 file the caller names** (size-capped), and `classify_files` / `tag_files` read up to 50 files matching a glob inside one folder (`tools.read_folder`: no hidden files, no `..`, nothing outside the folder, always sensitive), and `scan_diff` reads the added lines and commit messages of a commit range in any git work tree (`gitdiff.py`: no shell, refs checked then replaced by commit ids, `GIT_*` env dropped, size-capped, always sensitive). Treat that as a security-sensitive surface. **Widening approved by Martin (2026-10-30): `summarize_url`** fetches one public http(s) page (`fetch.py`: default ports only; every resolved address must be public, checked again after each of at most 3 redirects, and pinned for the connection; no `.local`/`.internal`/metadata/mapped-IPv6 tricks; timeout, size cap, text and html only; no cookies or auth; page text wrapped in `<data>`; `sensitive=true` by default). Never loosen those guards or add fetch options (custom headers, ports, proxies, other schemes) without discussing it first. **Widening approved by Martin (2026-10-31): `commit_message_staged`** runs one more git read, `git diff --cached` (`gitdiff.read_staged`: fixed argument list, the caller supplies only the folder, `GIT_*` env dropped, external diff and textconv off, size-capped and refused rather than cut, binary files skipped and listed, always sensitive with no parameter). Nothing else about git changed. Do not widen it further (recursive reads beyond the glob, other encodings, other tools reading folders, other git commands or user-controlled git options) without discussing it first.
- **Agents propose, never act.** Approved by Martin (2026-11-03): `gemini_agent` sends repo content to a cloud model (Gemini CLI, Google free tier). Its guards: the privacy map must label the repo `low` (no map, no run); the base commit must already be pushed unless the repo is in `unpushed_ok_repos`; the agent works only in a clone with its remote removed; no `--yolo`, `--sandbox` on, `--skip-trust` only together with refusing clones that carry `.gemini/` or `.env*`, approval mode `auto_edit` (default role) or `default` (reviewer); the policy file allows only tests and read-only git and denies remotes, network tools, installs and web tools. The output is a patch the caller applies. Never loosen any of these, add an approval-mode or policy parameter for callers, or let an agent write to the real repo without discussing it first. A new agent follows the same rules and gets its own eval before `route_task` may send work to it.
- Adding a tool: a thin wrapper in `server.py`, the logic in `tools.py`, a route entry in `config.py` (`TOOLS`), tests with the fake backend, and a row in the README table.

## This repo is PUBLIC
- No secrets, tokens, API keys, real hostnames, personal paths (`/Users/...`) or employer or work details, in code, tests, docs or commit messages. Test data must be invented.
- Do not commit `.venv/`, caches or `.env` files.
- Git identity for this repo is set locally to Martin Johansson with the GitHub no-reply address. Do not change it, and never put a personal email in a commit.
- **Do not push without the human's say-so, and never force-push.** History is public.
- Commit messages: short imperative subject, one logical change per commit.
- Other sessions may also be working in this repo. Run `git status -sb` and `git log --oneline -5` before you start, and do not revert commits you did not make.

## Style
Python 3.10+, type hints, small functions, `from __future__ import annotations`. Keep dependencies minimal (currently `mcp`, `httpx`, `jsonschema`).
