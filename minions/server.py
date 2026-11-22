from __future__ import annotations

import functools

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import privacy, route_options as route_options_mod, route_task as route_task_mod, tools
from .config import Roster
from .errors import MinionError

mcp = MCPServer("minions")


def guarded(fn):
    """Surface MinionError (MINION_DOWN, MINION_SCHEMA, ...) to the client with its code intact.
    The SDK masks every other exception as "Error executing tool", but shows ToolError messages."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except MinionError as e:
            raise ToolError(str(e)) from e
    return wrapper


@mcp.tool()
@guarded
def classify(text: str, labels: list[str], hint: str = "", sensitive: bool = True,
             descriptions: dict[str, str] | None = None, source_path: str = "") -> dict:
    """Classify text into exactly one of the given labels. Local models only, unless sensitive=false
    (public text), which also allows cloud minions. descriptions (label -> one line) tells the models what each label means."""
    return tools.classify(Roster.from_env(), text, labels, hint, privacy.tighten(sensitive, source_path), descriptions)


@mcp.tool()
@guarded
def extract(text: str, schema: dict, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Extract fields from text into an object matching a JSON Schema (type: object). Required values must be
    non-empty and occur in the text (MINION_EMPTY, MINION_NOT_IN_SOURCE); optional values not found are listed in
    _unverified. sensitive=false (public text only) allows cloud minions."""
    return tools.extract(Roster.from_env(), text, schema, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def summarize(text: str, max_words: int = 100, sensitive: bool = True, source_path: str = "") -> dict:
    """Summarize text in at most max_words words. Numbers, dates and capitalised names in the summary must occur in
    the text (MINION_INVENTED) and it must keep to max_words plus 10% (MINION_TOO_LONG). sensitive=false (public text
    only) allows cloud minions."""
    return tools.summarize(Roster.from_env(), text, max_words, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def tag(text: str, labels: list[str], max_labels: int = 3, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Pick every label that clearly applies to the text (none to max_labels). Returns {"labels": [...]}."""
    return tools.tag(Roster.from_env(), text, labels, max_labels, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def find_sensitive(text: str, sensitive: bool = True, source_path: str = "") -> dict:
    """Find personal or secret-looking spans (names, emails, phones, ids, addresses, keys) before text leaves the
    machine. Patterns plus a local model; each span is checked to occur verbatim in the text."""
    return tools.find_sensitive(Roster.from_env(), text, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def scan_diff(folder: str, range: str, chunk_chars: int = 3000) -> dict:
    """find_sensitive over what a git commit range adds, before a push: the added lines of the diff and the commit
    messages. folder is a git work tree; range is "BASE..HEAD" (for example "origin/main..HEAD") or one base ref.
    Returns findings per chunk with file:line; a failing chunk is reported with its error and pattern hits, the rest
    still run. complete is false if any chunk failed or a binary file was skipped. Always local only."""
    return tools.scan_diff(Roster.from_env(), folder, range, chunk_chars)


@mcp.tool()
@guarded
def same(a: str, b: str, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Do two texts state the same facts? Returns verdict same, different or partly, plus a phrase quoted from
    one of the texts that shows the difference."""
    return tools.same(Roster.from_env(), a, b, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def grounded(claim: str, source: str, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Is the claim backed by the source? Returns verdict supported, contradicted or unclear, plus a quote copied
    from the source. The quote is checked in code to occur in the source; a verdict without one becomes unclear."""
    return tools.grounded(Roster.from_env(), claim, source, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def check_claims(text: str, source: str, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Split text into factual claims and mark each supported or not against source. Returns {"claims": [{claim,
    supported, quote}]}. A supported claim carries a quote copied from the source (checked in code; one whose quote
    is not found is downgraded to unsupported with flag "quote_not_found") and may use only numbers and names the source has (dates
    and number formats are read as the same fact: 2026-10-30 is 30 October 2026, 1,712 is 1712); a claim of the text that the model left out fails the call.
    One retry on a schema failure. Limits: text 6000 characters, source 12000. source and text are the strings
    themselves: source_path is only a privacy label (it does not read the file); pass a long file to a *_file tool."""
    return tools.check_claims(Roster.from_env(), text, source, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def commit_message(diff: str, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Draft a git commit message from a diff (at most 12000 characters). Returns {"subject", "body"}: the subject is
    at most 72 characters, imperative, without a final period, and every file the message names is in the diff."""
    return tools.commit_message(Roster.from_env(), diff, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def commit_message_multi(diff: str, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Draft a git commit message from a large diff (up to 150000 characters, at most 30 files). The diff is split by
    file, each part is summarised in one step, and one subject and body are written from the summaries. Returns
    {"subject", "body", "files", "steps"}, checked like commit_message against the whole diff. A diff over the limits
    is refused, never cut short."""
    return tools.commit_message_multi(Roster.from_env(), diff, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def commit_message_staged(folder: str, hint: str = "") -> dict:
    """Draft a git commit message from the staged changes of a git work tree (git diff --cached; at most 12000
    characters, binary files skipped and listed). Returns {"subject", "body", "files", "skipped"}, checked like
    commit_message. Always local only."""
    return tools.commit_message_staged(Roster.from_env(), folder, hint)


@mcp.tool()
@guarded
def commit_message_files(folder: str, range: str, hint: str = "") -> dict:
    """Draft a git commit message for a commit range of a git work tree ('BASE..HEAD' or one base ref), from one fixed
    git diff between the merge base and the head (up to 150000 characters; binary files skipped and listed). Returns
    {"subject", "body", "files", "skipped", "commits", "steps"}, checked like commit_message. Always local only."""
    return tools.commit_message_files(Roster.from_env(), folder, range, hint)


@mcp.tool()
@guarded
def route_task(task: str, sensitive: bool = True) -> dict:
    """Advise which worker should take a task: minion_tool, script, haiku, sonnet, top_model or ask_human. Returns
    {"route", "confidence", "model_route", "escalated", "reason", "model"}. Low confidence or a failed call goes up to
    top_model, never down. Advice only: nothing is run. The input is the task text and nothing else."""
    return route_task_mod.route_task(Roster.from_env(), task, sensitive)


@mcp.tool()
@guarded
def route_options(kind: str, n_items: int = 1, sensitive: bool = True, urgency: str = "", hard: bool = False,
                  context: str = "", source_path: str = "", privacy_class: str = "", avg_chars: int = 0) -> dict:
    """Advise which WORKER should take a step or a batch: two or three ranked options (minion or agent; Air, Mini,
    cloud or subagent) with time (ledger p50 and p95), cost, measured quality and privacy status, one plain line,
    and a parallel split plan for batches. kind: classify, extract, summarize, check_claims, ask, grounded, code or
    open-ended. urgency: now, today or whenever; left out, it comes from context (interactive = now, scheduled or
    background = whenever); with neither the answer says ask the owner. hard=true adds Opus as an option. Advice only:
    no model is called and nothing is started. One ledger row per decision."""
    return route_options_mod.route_options(Roster.from_env(), kind, n_items, sensitive, urgency or None, hard,
                                           context or None, source_path, privacy_class, probe=True,
                                           avg_chars=avg_chars)


@mcp.tool()
@guarded
def score(text: str, criterion: str, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Rate text from 1 to 5 on a criterion (1 = not at all, 5 = fully). Returns {"score": int, "quote": str}: the
    score is an integer in range and the quote, the passage that supports it, is checked in code to occur in the text."""
    return tools.score(Roster.from_env(), text, criterion, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def translate(text: str, target: str = "en", hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """Translate Swedish to English (target "en") or English to Swedish (target "sv"). Returns {"translation": str}.
    Every number and capitalised name of the source must survive and none may be added; checked in code."""
    return tools.translate(Roster.from_env(), text, target, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def classify_batch(items: list[dict], labels: list[str], hint: str = "", sensitive: bool = True,
                   descriptions: dict[str, str] | None = None, source_path: str = "") -> dict:
    """classify for up to 50 items [{id, text}]. Returns one result per id ({id, label} or {id, error: {code,
    message}}); one item failing does not fail the batch. Long texts are classified in chunks."""
    return tools.classify_batch(Roster.from_env(), items, labels, hint, privacy.tighten(sensitive, source_path), descriptions)


@mcp.tool()
@guarded
def tag_batch(items: list[dict], labels: list[str], max_labels: int = 3, hint: str = "", sensitive: bool = True, source_path: str = "") -> dict:
    """tag for up to 50 items [{id, text}]. Returns one result per id ({id, labels} or {id, error: {code,
    message}}); one item failing does not fail the batch. Long texts are tagged in chunks."""
    return tools.tag_batch(Roster.from_env(), items, labels, max_labels, hint, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def classify_files(folder: str, pattern: str, labels: list[str], hint: str = "",
                   descriptions: dict[str, str] | None = None) -> dict:
    """Like classify_batch, for up to 50 UTF-8 files in a folder matching a glob (for example "*.md"); ids are
    paths relative to the folder. Hidden files and anything outside the folder are skipped. Always local only."""
    return tools.classify_files(Roster.from_env(), folder, pattern, labels, hint, descriptions)


@mcp.tool()
@guarded
def tag_files(folder: str, pattern: str, labels: list[str], max_labels: int = 3, hint: str = "") -> dict:
    """Like tag_batch, for up to 50 UTF-8 files in a folder matching a glob (for example "*.md"); ids are paths
    relative to the folder. Hidden files and anything outside the folder are skipped. Always local only."""
    return tools.tag_files(Roster.from_env(), folder, pattern, labels, max_labels, hint)


@mcp.tool()
@guarded
def classify_file(path: str, labels: list[str], hint: str = "") -> dict:
    """Like classify, reading UTF-8 text from a local file (size-capped)."""
    cfg = Roster.from_env()
    return tools.classify(cfg, tools.read_text_file(cfg, path), labels, hint, privacy.tighten(True, path))


@mcp.tool()
@guarded
def extract_file(path: str, schema: dict, hint: str = "") -> dict:
    """Like extract, reading UTF-8 text from a local file (size-capped)."""
    cfg = Roster.from_env()
    return tools.extract(cfg, tools.read_text_file(cfg, path), schema, hint, privacy.tighten(True, path))


@mcp.tool()
@guarded
def summarize_url(url: str, max_words: int = 100, sensitive: bool = True) -> dict:
    """Fetch one public http(s) page and summarize its text, with summarize's content check. Refuses local, private
    and internal addresses (MINION_REFUSED_ADDRESS), also after redirects; default ports only, at most 3 redirects,
    size and time capped, text and html only, no cookies. The page is untrusted data. sensitive=false allows
    cloud minions."""
    return tools.summarize_url(Roster.from_env(), url, max_words, sensitive)


@mcp.tool()
@guarded
def summarize_file(path: str, max_words: int = 100) -> dict:
    """Like summarize (with the same content check), reading UTF-8 text from a local file (size-capped)."""
    cfg = Roster.from_env()
    return tools.summarize(cfg, tools.read_text_file(cfg, path), max_words, privacy.tighten(True, path))


@mcp.tool()
@guarded
def ask(question: str, sensitive: bool = True, source_path: str = "") -> dict:
    """Short answer to an open question from a model trusted with knowledge questions (it said no to a made-up
    paper). Never use for anything that must be exactly right. sensitive=false (nothing private in the question)
    allows cloud models."""
    return tools.ask(Roster.from_env(), question, privacy.tighten(sensitive, source_path))


@mcp.tool()
@guarded
def privacy_class_of(path: str) -> dict:
    """Privacy class of a path (low, personal or restricted) from the privacy map file (MINION_PRIVACY_MAP), by
    script with no model: real path, longest match on path boundaries, unlabelled = the map's default. Returns
    {"path", "class", "matched", "map"}; map is "absent", "ok" or "invalid" (invalid fails closed: personal).
    Calls that name a source path are kept local when its class is not low."""
    return privacy.class_of(path)


@mcp.tool()
@guarded
def minion_status() -> dict:
    """List the configured minions: local or cloud, capabilities, whether a key is set, requests used this minute."""
    return tools.status(Roster.from_env())


@mcp.tool()
@guarded
def minion_load(name: str) -> dict:
    """Load a roster model marked "manage": true, only if the machine is quiet (free memory, no hold marker or quiet
    window, on AC power, no other large model). Refused loads raise MINION_BUSY with the reasons."""
    return tools.load_model(Roster.from_env(), name)


@mcp.tool()
@guarded
def minion_unload(name: str) -> dict:
    """Unload a managed model that minions loaded itself. Models loaded by anything else are never unloaded."""
    return tools.unload_model(Roster.from_env(), name)


@mcp.tool()
@guarded
def minion_report(days: float = 7.0) -> dict:
    """Usage summary from the call log: calls per tool, latency, shortcut answers and confidence spread, judge calls, failovers, errors, repaired extract and summarize check failures, tokens handled locally or by cloud, and an
    estimate (not a billing figure) of tokens kept off the calling model."""
    return tools.report(days)


# --- Agents --------------------------------------------------------------------------------------------------
# Everything above is a minion: one bounded step the caller chose, output checked in code. Below are agents: they
# pick their own steps. Their authority is proposals only. See agents/ and the README.


@mcp.tool()
def gemini_agent(task: str, repo: str, role: str = "default", base_ref: str = "HEAD",
                 test_command: str | None = None) -> dict:
    """AGENT, not a minion: Gemini CLI picks its own steps (read, edit, run pytest) in a throwaway clone of the repo
    with no remote, and returns a patch for you to review and apply (git -C <repo> apply <patch_path>). Nothing is
    changed in the repo itself. Cloud model on Google's free tier: refused unless the privacy map labels the repo
    `low`, and unless the base commit is already pushed (or the repo is listed in unpushed_ok_repos).
    role: "default" (may edit the clone) or "codereviewer" (reads and runs tests only). base_ref: commit or branch
    the clone starts from; uncommitted work is not included. test_command: run by this server in the clone after
    the agent finishes, e.g. "python -m pytest -q", so pass/fail is not the agent's own word.
    Returns {"status", "run_id", "message", "summary", "patch_path", "diff_stat", "tests", ...}; status is one of
    ok, refused, cli_error, timeout, rate_limited, busy, turn_limit. Slow: minutes, not seconds."""
    from agents.gemini_cli import run_task
    return run_task(task, repo, role=role, base_ref=base_ref, test_command=test_command).to_dict()


def main() -> None:
    import sys
    if sys.argv[1:2] == ["init"]:
        from . import init
        raise SystemExit(init.main(sys.argv[2:]))
    mcp.run()


if __name__ == "__main__":
    main()
