"""The handoff form (what one agent or session asks another to do) and the result form the worker returns.

Both are closed schemas checked in code: unknown keys are errors, nothing is coerced. Authority ladder:
0 answer, 1 propose, 2 act locally (own branch, own worktree, tests, local commit), 3 publish (push, merge into
the default branch). The queue refuses 3: publishing stays with the human.
"""
from __future__ import annotations

import re

from minions.errors import HandoffInvalid, HandoffRefused, ResultRejected

AUTHORITY = {0: "answer", 1: "propose", 2: "act locally", 3: "publish"}
PRIVACY = ("low", "personal", "restricted")
STATUS = ("done", "failed", "blocked")
DEFAULT_BRANCHES = ("main", "master", "trunk", "develop", "default")

ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
LANE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
PATH = re.compile(r"^[A-Za-z0-9_./-]{1,300}$")
TOPIC = re.compile(r"^[a-z0-9][a-z0-9._-]{0,48}$")
WORD = re.compile(r"^[A-Za-z0-9_./=@+-]{1,100}$")    # a test-command word: no spaces, quotes, colons or shell characters
TLDR = re.compile(r"^TLDR: \S[^\n]*, because [^\n]+; [^\n]+\.$")

_REQUIRED = ("id", "goal", "inputs", "done_when", "authority", "lane", "results_to", "privacy_class", "submitted_by")
_OPTIONAL = ("needs", "after", "branch", "repo", "test_command")
_NEEDS = ("model", "mem_gb", "sandbox")
_RESULT_KEYS = ("id", "status", "summary_tldr", "artifacts", "branch", "diff_stat", "tests")


def _line(v, name: str, limit: int = 300) -> str:
    if not isinstance(v, str) or not v.strip() or len(v) > limit or "\n" in v or "\r" in v or "\0" in v:
        raise HandoffInvalid(f"{name} must be one non-empty line of at most {limit} characters")
    return v


def _strings(v, name: str, limit: int = 500, allow_empty: bool = True) -> list:
    if not isinstance(v, list) or (not v and not allow_empty) or len(v) > 100:
        raise HandoffInvalid(f"{name} must be a list of at most 100 lines" + ("" if allow_empty else ", not empty"))
    return [_line(x, f"{name}[]", limit) for x in v]


def _int(v, name: str, lo: int = 0) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        raise HandoffInvalid(f"{name} must be an integer >= {lo}")
    return v


def _closed(d, allowed, name: str, required=()) -> None:
    if not isinstance(d, dict):
        raise HandoffInvalid(f"{name} must be an object")
    extra = set(d) - set(allowed)
    if extra:
        raise HandoffInvalid(f"{name}: unknown key(s) {sorted(extra)}; the form is closed")
    missing = [k for k in required if k not in d]
    if missing:
        raise HandoffInvalid(f"{name}: missing key(s) {missing}")


def is_code(h: dict) -> bool:
    """A code job is one that acts locally (authority 2): it must come back with a branch, a diff and tests."""
    return h["authority"] == 2


def validate_handoff(h) -> dict:
    """Return the normalised handoff (defaults filled in) or raise HandoffInvalid / HandoffRefused."""
    _closed(h, _REQUIRED + _OPTIONAL, "handoff", _REQUIRED)
    out = {}
    if not isinstance(h["id"], str) or not ID.match(h["id"]):
        raise HandoffInvalid("id must be letters, digits, '_', '.', '-' (1-64, starting with a letter or digit)")
    out["id"] = h["id"]
    out["goal"] = _line(h["goal"], "goal", 200)
    out["inputs"] = _strings(h["inputs"], "inputs")
    out["done_when"] = _strings(h["done_when"], "done_when", allow_empty=False)
    a = h["authority"]
    if isinstance(a, bool) or not isinstance(a, int) or a not in AUTHORITY:
        raise HandoffInvalid("authority must be 0 (answer), 1 (propose), 2 (act locally) or 3 (publish)")
    if a == 3:
        raise HandoffRefused("authority 3 (publish: push, merge into the default branch) is never queued; "
                             "publishing stays with the human")
    out["authority"] = a
    if not isinstance(h["lane"], str) or not LANE.match(h["lane"]):
        raise HandoffInvalid("lane must be lowercase letters, digits and '-' (1-32)")
    out["lane"] = h["lane"]
    needs = h.get("needs", {})
    _closed(needs, _NEEDS, "needs")
    n = {}
    if "model" in needs:
        n["model"] = _line(needs["model"], "needs.model", 100)
    if "mem_gb" in needs:
        v = needs["mem_gb"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or v > 4096:
            raise HandoffInvalid("needs.mem_gb must be a number >= 0")
        n["mem_gb"] = v
    if "sandbox" in needs:
        if not isinstance(needs["sandbox"], bool):
            raise HandoffInvalid("needs.sandbox must be true or false")
        n["sandbox"] = needs["sandbox"]
    out["needs"] = n
    after = h.get("after", [])
    if not isinstance(after, list) or len(after) > 50 or any(not isinstance(x, str) or not ID.match(x) for x in after):
        raise HandoffInvalid("after must be a list of job ids")
    if h["id"] in after or len(set(after)) != len(after):
        raise HandoffInvalid("after must not list the job itself or repeat an id")
    out["after"] = list(after)
    r = h["results_to"]
    if not isinstance(r, str) or not PATH.match(r) or ".." in r.split("/") or r.startswith("-") or r.endswith("/"):
        raise HandoffInvalid("results_to must be a plain file path (letters, digits, '_', '.', '/', '-'; no '..')")
    out["results_to"] = r
    if h["privacy_class"] not in PRIVACY:
        raise HandoffInvalid(f"privacy_class must be one of {PRIVACY}")
    out["privacy_class"] = h["privacy_class"]
    if not isinstance(h["submitted_by"], str) or not ID.match(h["submitted_by"]):
        raise HandoffInvalid("submitted_by must be a short identifier")
    out["submitted_by"] = h["submitted_by"]
    b = h.get("branch")
    if a == 2:
        out["branch"] = check_branch(b, out["lane"])
    elif b is not None:
        raise HandoffInvalid("branch is only for authority 2 code jobs")
    if "repo" in h:
        r = h["repo"]
        if not isinstance(r, str) or not r.startswith("/") or not PATH.match(r) or ".." in r.split("/"):
            raise HandoffInvalid("repo must be an absolute plain path (letters, digits, '_', '.', '/', '-'; no '..')")
        out["repo"] = r
    elif a == 2:
        raise HandoffInvalid("an authority 2 job must name its repo")
    if "test_command" in h:
        t = h["test_command"]
        if a != 2:
            raise HandoffInvalid("test_command is only for authority 2 code jobs")
        if not isinstance(t, list) or not 1 <= len(t) <= 20 or any(not isinstance(w, str) or not WORD.match(w) for w in t):
            raise HandoffInvalid("test_command must be 1-20 plain argument words (no spaces, quotes or shell characters)")
        out["test_command"] = list(t)
    elif a == 2:
        raise HandoffInvalid("an authority 2 job must give a test_command")
    return out


def check_branch(b, lane: str) -> str:
    """`<lane>/<topic>`, never the default branch."""
    if not isinstance(b, str) or "/" not in b:
        raise HandoffInvalid("an authority 2 job must name a branch '<lane>/<topic>'")
    head, _, topic = b.partition("/")
    if head != lane or not TOPIC.match(topic) or ".." in topic or topic.endswith((".lock", ".")):
        raise HandoffInvalid(f"branch must match '{lane}/<topic>' (topic: lowercase letters, digits, '.', '_', '-')")
    return b


def validate_result(r, handoff: dict) -> dict:
    """The worker's result form, checked against its handoff. Code jobs (authority 2) are held to the trusted-harness
    rule: a `done` result needs the agreed branch, a non-empty diff and a test run with counts and no failures."""
    try:
        _closed(r, _RESULT_KEYS, "result", ("id", "status", "summary_tldr", "artifacts"))
        if r["id"] != handoff["id"]:
            raise HandoffInvalid("result id does not match the handoff id")
        if r["status"] not in STATUS:
            raise HandoffInvalid(f"status must be one of {STATUS}")
        if not isinstance(r["summary_tldr"], str) or len(r["summary_tldr"]) > 400 or not TLDR.match(r["summary_tldr"]):
            raise HandoffInvalid("summary_tldr must be one line: 'TLDR: <what>, because <why>; <outcome>.'")
        _strings(r["artifacts"], "artifacts")
        code = is_code(handoff)
        extra = [k for k in ("branch", "diff_stat", "tests") if k in r]
        if extra and not code:
            raise HandoffInvalid(f"{extra} are only for code (authority 2) jobs")
        if "branch" in r and r["branch"] != handoff["branch"]:
            raise HandoffInvalid("result branch is not the branch the handoff named")
        if "diff_stat" in r:
            d = r["diff_stat"]
            _closed(d, ("files", "insertions", "deletions"), "diff_stat", ("files", "insertions", "deletions"))
            for k in d:
                _int(d[k], f"diff_stat.{k}")
        if "tests" in r:
            t = r["tests"]
            _closed(t, ("command", "passed", "failed"), "tests", ("command", "passed", "failed"))
            _line(t["command"], "tests.command", 300)
            _int(t["passed"], "tests.passed")
            _int(t["failed"], "tests.failed")
        if code and r["status"] == "done":
            d, t = r.get("diff_stat"), r.get("tests")
            if "branch" not in r:
                raise HandoffInvalid("a done code job must report its branch")
            if not d or d["files"] < 1 or d["insertions"] + d["deletions"] < 1:
                raise HandoffInvalid("a done code job must report a non-empty diff")
            if not t or t["passed"] + t["failed"] < 1:
                raise HandoffInvalid("a done code job must report a test run (command and counts)")
            if t["failed"]:
                raise HandoffInvalid("a done code job cannot have failing tests; report it as failed or blocked")
    except ResultRejected:
        raise
    except HandoffInvalid as e:
        raise ResultRejected(str(e).split(": ", 1)[-1]) from e
    return r


def enforce_ladder(h: dict) -> dict:
    """Last check before anything is queued, run again on the already-validated form so no caller can skip it:
    authority 3 is refused, authority 2 needs a `<lane>/<topic>` branch, lower rungs carry no branch."""
    a = h.get("authority")
    if a == 3:
        raise HandoffRefused("authority 3 (publish) is never queued; publishing stays with the human")
    if a == 2:
        check_branch(h.get("branch"), h.get("lane"))
    elif h.get("branch") is not None:
        raise HandoffInvalid("branch is only for authority 2 code jobs")
    return h


def failed_result(handoff: dict, why: str) -> dict:
    """A result the adapter writes itself when the worker produced none (or an invalid one). Fixed text only."""
    return {"id": handoff["id"], "status": "failed", "artifacts": [],
            "summary_tldr": f"TLDR: Did not finish {handoff['id']}, because {why}; marked failed."}
