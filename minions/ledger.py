"""Run ledger (stage 1 of docs/orchestration-design.md): one text-free JSON line per call, or per step done without a
minion, appended to `ledger.jsonl`.

Location: `MINION_LEDGER` (a file path) if set, else `ledger.jsonl` next to the `MINION_LOG` file, else off.
Rows hold no input text, no labels and no answers. The only writer is `row()`, which validates against a closed
schema first: unknown keys are refused, every string must be a short identifier (letters, digits, `_ . : -`, so a
sentence cannot get in), and `tldr` must equal the fixed template built from the other fields. A bad row raises
`LedgerRowError` (`MINION_LEDGER_ROW`); the call-log writer catches it, because logging must never break a tool call.

Entry point for steps done without a minion (kind of step only, never private text):
    python -m minions.ledger note --what summarize_note --could-have summarize
    python -m minions.ledger note --what rename_files --no-fit needs_shell
    python -m minions.ledger fit --since 1731150000       # the closing "Minions: ..." line for those rows
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

from .errors import MinionError

_IDENT = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
KINDS = ("call", "note", "decision")
URGENCY = ("now", "today", "whenever", "unknown")   # route_options decisions
# Fixed vocabulary for `why` on call rows; the template turns each into a phrase. Notes use their own.
WHY = {
    "route": "that is the route for this tool",
    "shortcut": "the decision shortcut was confident",
    "shortcut_escalated": "the shortcut was not confident enough",
    "quorum_miss": "the quorum did not agree",
    "check_failed": "a code check failed",
    "failover": "a model was rate limited or busy",
    "error": "the call failed",
    "budget": "a level budget was used up",
    "escalated": "the ladder moved up a level",
    "privacy_stop": "a private step may not go to a cloud model",
    "escalation_exhausted": "the ladder budget ran out",
    # route_options decisions
    "cheapest_adequate": "it is the cheapest adequate worker for the urgency",
    "fastest_adequate": "it is the fastest adequate worker the urgency allows",
    "free_queue": "a free worker can wait for it",
    "only_allowed": "it is the only worker the privacy rules allow",
    "none_allowed": "no worker is allowed for this step",
}
_ROW_KEYS = {"ts", "id", "kind", "what", "task_class", "sensitive", "worker", "host", "card", "tried",
             "escalated_to", "check", "latency_s", "tokens", "tok_s", "why", "cost_est", "could_have", "no_fit",
             "error", "cloud", "rung", "urgency", "n_items", "confidence", "p_choice", "tldr"}
_REQUIRED = {"ts", "id", "kind", "what", "tldr"}


class LedgerRowError(MinionError):
    code = "MINION_LEDGER_ROW"


def path() -> Path | None:
    p = os.environ.get("MINION_LEDGER", "").strip()
    if p:
        return Path(p).expanduser()
    log = os.environ.get("MINION_LOG", "").strip()
    return Path(log).expanduser().parent / "ledger.jsonl" if log else None


def _ident(v, name: str) -> None:
    if not isinstance(v, str) or not _IDENT.match(v):
        raise LedgerRowError(f"field {name!r} must be a short identifier, not free text")


def _num(v, name: str) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise LedgerRowError(f"field {name!r} must be a number")


def make_tldr(r: dict) -> str:
    """Fixed template, hub format `<what was done>, because <why>; <outcome>.` Built from fields only."""
    if r["kind"] == "note":
        if r.get("could_have"):
            because, outcome = f"a minion ({r['could_have']}) would have fit", "noted as a hole"
        elif r.get("no_fit"):
            because, outcome = f"no minion fits ({r['no_fit']})", "noted"
        else:
            because, outcome = "it was not a minion step", "noted"
        return f"Did {r['what']} without a minion, because {because}; {outcome}."
    if r["kind"] == "decision":
        n = len(r.get("tried") or [])
        because = WHY.get(r.get("why") or "none_allowed", WHY["none_allowed"])
        return (f"Advised {r.get('worker') or 'no worker'} for {r['what']} ({r.get('urgency', 'unknown')}), "
                f"because {because}; {n} option{'s' if n != 1 else ''} offered.")
    where = "on a cloud model" if r.get("cloud") else "locally"
    who = r.get("worker") or "no model"
    if r.get("rung"):
        who = f"the {r['rung']} level"
    if r.get("sensitive"):
        where += " (private input)"
    because = WHY.get(r.get("why") or "route", WHY["route"])
    chk = r.get("check") or {}
    if r.get("rung") and r.get("escalated_to") and not chk.get("passed"):
        outcome = f"the code check failed and the ladder moved up to {r['escalated_to']}"
    elif r.get("error"):
        outcome = f"failed with {r['error']}"
    elif chk.get("passed"):
        outcome = "the code check passed" if not chk.get("kind") else f"the code check passed after {chk['kind']} was repaired"
    else:
        outcome = "the code check failed"
    return f"Ran {r['what']} on {who} {where}, because {because}; {outcome}."


def validate(r: dict) -> dict:
    """Refuse anything that is not the closed, text-free schema. Returns the row."""
    if not isinstance(r, dict):
        raise LedgerRowError("a row must be an object")
    extra = set(r) - _ROW_KEYS
    if extra:
        raise LedgerRowError(f"unknown field(s) {sorted(extra)}: rows are a closed schema with no free text")
    missing = _REQUIRED - set(r)
    if missing:
        raise LedgerRowError(f"missing field(s) {sorted(missing)}")
    if r["kind"] not in KINDS:
        raise LedgerRowError(f"kind must be one of {KINDS}")
    for k in ("id", "what", "task_class", "worker", "host", "card", "escalated_to", "could_have", "no_fit",
              "error", "rung"):
        if r.get(k) is not None:
            _ident(r[k], k)
    if r.get("urgency") is not None and r["urgency"] not in URGENCY:
        raise LedgerRowError(f"urgency must be one of {URGENCY}")
    if r.get("why") is not None and r["why"] not in WHY:
        raise LedgerRowError(f"why must be one of {sorted(WHY)}")
    for k in ("ts", "latency_s", "tok_s", "cost_est", "n_items"):
        if r.get(k) is not None:
            _num(r[k], k)
    for k in ("confidence", "p_choice"):   # a decision model's two numbers, kept apart so they can be compared later
        if r.get(k) is not None:
            _num(r[k], k)
            if not 0 <= r[k] <= 1:
                raise LedgerRowError(f"field {k!r} must be in 0..1")
    for k in ("sensitive", "cloud"):
        if r.get(k) is not None and not isinstance(r[k], bool):
            raise LedgerRowError(f"field {k!r} must be true or false")
    if r.get("tried") is not None:
        if not isinstance(r["tried"], list):
            raise LedgerRowError("tried must be a list of model names")
        for m in r["tried"]:
            _ident(m, "tried")
    if r.get("check") is not None:
        c = r["check"]
        if not isinstance(c, dict) or set(c) - {"passed", "kind"} or not isinstance(c.get("passed"), bool):
            raise LedgerRowError("check must be {passed: bool, kind: code or null}")
        if c.get("kind") is not None:
            _ident(c["kind"], "check.kind")
    if r.get("tokens") is not None:
        t = r["tokens"]
        if not isinstance(t, dict) or set(t) - {"prompt", "completion"}:
            raise LedgerRowError("tokens must be {prompt, completion}")
        for k, v in t.items():
            if v is not None:
                _num(v, f"tokens.{k}")
    if r["kind"] == "note" and r.get("could_have") and r.get("no_fit"):
        raise LedgerRowError("a note is either could_have or no_fit, not both")
    if r["tldr"] != make_tldr(r):
        raise LedgerRowError("tldr must be the fixed template built from the other fields")
    return r


def row(kind: str = "call", *, what: str, task_class: str | None = None, sensitive: bool | None = None,
        worker: str | None = None, host: str | None = None, card: str | None = None, tried: list | None = None,
        escalated_to: str | None = None, check: dict | None = None, latency_s: float | None = None,
        tokens: dict | None = None, why: str | None = None, cost_est: float | None = None,
        could_have: str | None = None, no_fit: str | None = None, error: str | None = None,
        cloud: bool | None = None, rung: str | None = None, urgency: str | None = None, n_items: int | None = None,
        confidence: float | None = None, p_choice: float | None = None, ts: float | None = None, write: bool = True) -> dict:
    """The one writer. Builds the id, the tok/s and the TLDR, validates, appends. Returns the row (even when the
    ledger is off or the write fails: logging must never break a caller)."""
    comp = (tokens or {}).get("completion")
    r = {"ts": round(ts if ts is not None else time.time()), "id": f"{kind}-{uuid.uuid4().hex[:8]}", "kind": kind,
         "what": what, "task_class": task_class, "sensitive": sensitive, "worker": worker, "host": host,
         "card": card, "tried": tried, "escalated_to": escalated_to, "check": check,
         "latency_s": latency_s, "tokens": tokens,
         "tok_s": round(comp / latency_s, 1) if comp and latency_s else None,
         "why": why, "cost_est": cost_est, "could_have": could_have, "no_fit": no_fit, "error": error,
"cloud": cloud, "rung": rung, "urgency": urgency, "n_items": n_items,
         "confidence": confidence, "p_choice": p_choice}
    r = {k: v for k, v in r.items() if v is not None}
    r["tldr"] = make_tldr(r)
    validate(r)
    p = path()
    if write and p is not None:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a") as f:
                f.write(json.dumps(r) + "\n")
        except OSError:
            pass
    return r


def call_row(tool: str, sensitive: bool, started: float, meta: dict | None, error: str | None,
             usage: dict | None) -> dict:
    """Build and append the ledger row for one tool call from what calllog.record already has (no text)."""
    meta, usage = meta or {}, usage or {}
    short = meta.get("shortcut") or {}
    fast = list(meta.get("fast") or [])
    judge = meta.get("judge")
    worker = (short.get("model") if short and not short.get("escalated") else None) or (fast[0] if fast else None) or judge
    tried = [m for m in dict.fromkeys([short.get("model"), *fast, judge]) if m]
    failures = list(meta.get("check_failures") or [])
    if error:
        why = "error"
    elif failures:
        why = "check_failed"
    elif short:
        why = "shortcut_escalated" if short.get("escalated") else "shortcut"
    elif meta.get("failover"):
        why = "failover"
    elif judge:
        why = "quorum_miss"
    else:
        why = "route"
    # A repaired schema failure is a check that failed first; an error is a failed call, not a failed check.
    kind = failures[0] if failures else (error if error and error.startswith("MINION_") else None)
    cloud = True if usage.get("cloud") else None
    nums = short or meta.get("route_p") or {}
    conf, p_choice = (nums.get(k) if isinstance(nums.get(k), (int, float)) and not isinstance(nums.get(k), bool) else None
                      for k in ("confidence", "p_choice"))
    tokens = None
    if usage.get("prompt_tokens") is not None or usage.get("completion_tokens") is not None:
        tokens = {"prompt": usage.get("prompt_tokens"), "completion": usage.get("completion_tokens")}
    return row("call", what=tool, sensitive=sensitive, worker=worker, tried=tried or None, escalated_to=judge,
               check={"passed": error is None, "kind": kind if not error else None}, why=why,
               latency_s=round(time.time() - started, 2), tokens=tokens, error=error, cloud=cloud,
               cost_est=None if cloud else 0.0, confidence=conf, p_choice=p_choice)   # no rate table yet: cloud cost stays unknown, never guessed


def note(what: str, could_have: str | None = None, no_fit: str | None = None, **kw) -> dict:
    """A step done without a minion: kind of step only."""
    return row("note", what=what, could_have=could_have, no_fit=no_fit, **kw)


def read(since: float = 0.0, p: Path | None = None) -> list:
    p = p or path()
    if p is None or not p.is_file():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("ts", 0) >= since and "kind" in r:
            out.append(r)
    return out


def fit_line(rows: list) -> str:
    """The closing line for a task's rows: `Minions: used X for Y; could have done Y with X; no fit: reason`.
    Rendered from rows, not hand-written. No rows means no fit was recorded."""
    used = dict.fromkeys(r["what"] for r in rows if r.get("kind") == "call" and not r.get("error"))
    parts = []
    if used:
        parts.append("used " + ", ".join(used))
    could = list(dict.fromkeys(f"{r['what']} with {r['could_have']}" for r in rows if r.get("could_have")))
    if could:
        parts.append("could have done " + ", ".join(could))
    nofit = list(dict.fromkeys(r["no_fit"] for r in rows if r.get("no_fit")))
    if nofit:
        parts.append("no fit: " + ", ".join(nofit))
    return "Minions: " + ("; ".join(parts) if parts else "no fit: no steps recorded")


def summary(rows: list) -> dict:
    """What minion_report adds from ledger rows: workers, why, escalations, check results, cost, notes."""
    calls = [r for r in rows if r.get("kind") == "call"]
    notes = [r for r in rows if r.get("kind") == "note"]
    count = lambda xs: {k: xs.count(k) for k in sorted(set(xs))}
    return {"rows": len(rows), "calls": len(calls),
            "by_worker": count([r["worker"] for r in calls if r.get("worker")]),
            "why": count([r["why"] for r in calls if r.get("why")]),
            "escalated": sum(1 for r in calls if r.get("escalated_to")),
            "check_passed": sum(1 for r in calls if (r.get("check") or {}).get("passed")),
            "check_failed": sum(1 for r in calls if r.get("check") and not r["check"]["passed"]),
            "cost_est": round(sum(r.get("cost_est") or 0 for r in calls), 4),
            "cost_unknown_calls": sum(1 for r in calls if r.get("cost_est") is None),
            "notes": {"could_have": count([f"{r['what']}:{r['could_have']}" for r in notes if r.get("could_have")]),
                      "no_fit": count([r["no_fit"] for r in notes if r.get("no_fit")])}}


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m minions.ledger")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("note", help="record a step done without a minion (kind of step only)")
    n.add_argument("--what", required=True)
    n.add_argument("--could-have", dest="could_have")
    n.add_argument("--no-fit", dest="no_fit")
    n.add_argument("--worker", help="a subagent lane such as agent:haiku, to record its real timing")
    n.add_argument("--latency", type=float, help="seconds the whole step took (with --worker)")
    n.add_argument("--items", type=int, help="how many items the step covered (with --worker)")
    f = sub.add_parser("fit", help="print the closing Minions line for rows since a timestamp")
    f.add_argument("--since", type=float, default=0.0)
    a = ap.parse_args(argv)
    if path() is None:
        print("no ledger: set MINION_LEDGER or MINION_LOG", file=sys.stderr)
        return 2
    if a.cmd == "note":
        try:
            r = note(a.what, a.could_have, a.no_fit, worker=a.worker, latency_s=a.latency, n_items=a.items)
        except LedgerRowError as e:
            print(e, file=sys.stderr)
            return 1
        print(r["tldr"])
    else:
        print(fit_line(read(a.since)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
