"""The escalation ladder (docs/orchestration-design.md section 7, minimum slice; criteria in
docs/escalation-criteria.md).

Opt-in: set `MINION_ESCALATION` (inline JSON or a file path) to a policy. Without it nothing here runs.

Levels the server runs itself: `minion` (fast route, judge off) and `judge` (the route with its judge). Levels above
are agent-level (`haiku`, `sonnet`, `top_model`): the server never calls a Claude model. When the local levels are
used up it returns {"escalate": <next level>, "reason": "<CODE> x<n>", "attempts": [...]} and the calling session
applies it (see skills/escalate/SKILL.md).

Only code-check failures count (SchemaError and subclasses, an empty answer, NoQuorum, MINION_BUDGET). Soft failures
(rate limit, busy) and hard failures (down, backend error, load failed, bad input) are not caught here: they
propagate exactly as before. A sensitive step never gets an escalate result to a cloud level.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import ledger
from .errors import BadConfig, BudgetExceeded, EmptyValue, MinionError, NoQuorum, SchemaError

LOCAL = ("minion", "judge")
CLOUD = ("haiku", "sonnet", "top_model")
DEFAULT_LADDER = LOCAL + CLOUD
COUNTED = (SchemaError, NoQuorum, BudgetExceeded)
_DEFAULT_LEVEL = {"seconds": 300.0, "tokens": 50000}
_DEFAULT_TOTAL = {"seconds": 900.0, "tokens": 150000}
_POLICY_KEYS = {"failures_per_level", "ladder", "budgets", "total"}

_suspended: contextvars.ContextVar[bool] = contextvars.ContextVar("minion_ladder_suspended", default=False)


@contextlib.contextmanager
def suspended():
    """Batch, chunked and composite tools run their inner calls with the ladder off: an escalate dict must never
    appear inside another tool's result."""
    tok = _suspended.set(True)
    try:
        yield
    finally:
        _suspended.reset(tok)


@dataclass(frozen=True)
class Policy:
    failures_per_level: int = 2
    ladder: tuple = DEFAULT_LADDER
    budgets: dict = field(default_factory=dict)   # level -> {"seconds", "tokens"}
    total: dict = field(default_factory=lambda: dict(_DEFAULT_TOTAL))

    def budget(self, level: str) -> dict:
        return {**_DEFAULT_LEVEL, **self.budgets.get(level, {})}

    @classmethod
    def from_dict(cls, raw) -> "Policy":
        if not isinstance(raw, dict):
            raise BadConfig("escalation policy must be an object")
        extra = set(raw) - _POLICY_KEYS
        if extra:
            raise BadConfig(f"unknown escalation policy key(s) {sorted(extra)}: the privacy gate has no key")
        n = raw.get("failures_per_level", 2)
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 5:
            raise BadConfig("failures_per_level must be an integer from 1 to 5")
        ladder = tuple(raw.get("ladder", DEFAULT_LADDER))
        if not ladder or any(l not in DEFAULT_LADDER for l in ladder) or len(set(ladder)) != len(ladder):
            raise BadConfig(f"ladder must be unique levels from {list(DEFAULT_LADDER)}")
        if not any(l in LOCAL for l in ladder):
            raise BadConfig("ladder needs at least one local level (minion or judge): the server can only count "
                            "failures at levels it runs")
        if ladder != tuple(sorted(ladder, key=DEFAULT_LADDER.index)):
            raise BadConfig("ladder levels must keep the order minion, judge, haiku, sonnet, top_model "
                            "(no cloud level before a local one)")

        def limits(d, where) -> dict:
            if not isinstance(d, dict) or set(d) - {"seconds", "tokens"}:
                raise BadConfig(f"{where}: expected {{seconds, tokens}}")
            for k, v in d.items():
                if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                    raise BadConfig(f"{where}.{k} must be a positive number")
            return dict(d)

        budgets = {}
        for lvl, d in (raw.get("budgets") or {}).items():
            if lvl not in DEFAULT_LADDER:
                raise BadConfig(f"budgets: unknown level {lvl!r}")
            budgets[lvl] = limits(d, f"budgets.{lvl}")
        total = {**_DEFAULT_TOTAL, **limits(raw.get("total") or {}, "total")}
        return cls(n, ladder, budgets, total)

    @classmethod
    def from_env(cls, env=os.environ) -> "Policy | None":
        src = env.get("MINION_ESCALATION", "").strip()
        if not src:
            return None
        try:
            raw = json.loads(src if src.startswith("{") else Path(src).expanduser().read_text())
        except (OSError, ValueError) as e:
            raise BadConfig(f"cannot read MINION_ESCALATION: {e}") from e
        return cls.from_dict(raw)


def active() -> "Policy | None":
    """The policy for this call, or None (ladder off, or suspended inside a composite tool)."""
    return None if _suspended.get() else Policy.from_env()


def _mark(e: MinionError, reason: str) -> MinionError:
    e.args = (f"{e.args[0]} [ladder: {reason}]",) + e.args[1:]
    e.ladder = reason
    return e


def check_not_empty(out) -> None:
    """An answer whose values are all empty is not an answer (skipped where empty is a valid answer: tag with no
    label that applies, extract with no required field)."""
    vals = list(out.values()) if isinstance(out, dict) else [out]
    if not any(v not in ("", None, [], {}) for v in vals):
        raise EmptyValue("the answer is empty")


def _log(tool, sensitive, rung, ok, code, why, started, used, escalated_to=None) -> None:
    try:
        ledger.row("call", what=tool, sensitive=sensitive, rung=rung, why=why, escalated_to=escalated_to,
                   check={"passed": ok, "kind": code}, latency_s=round(started, 2),
                   tokens={"prompt": used, "completion": None} if used else None)
    except Exception:
        pass   # logging must never break a call


def climb(policy: Policy, tool: str, attempt, *, sensitive: bool, has_judge: bool, usage=None,
          clock=time.monotonic, allow_empty: bool = False) -> tuple:
    """attempt(level) -> (out, meta) for a local level, or raises. usage() -> tokens used so far (default 0).
    Returns ("ok", out, meta) or ("escalate", result_dict, None). Raises the last failure, marked
    `[ladder: privacy]` or `[ladder: escalation_exhausted]`, when the ladder cannot go on."""
    usage = usage or (lambda: 0)
    levels = [l for l in policy.ladder if l != "judge" or has_judge]
    t_start, k_start = clock(), usage()
    attempts: list = []
    last: MinionError | None = None
    spent: dict = {}

    def over_total() -> bool:
        return (clock() - t_start >= policy.total["seconds"] or usage() - k_start >= policy.total["tokens"])

    def stop(reason: str, rung: str | None):
        _log(tool, sensitive, rung, False, last.code if last else None, reason, 0, 0)
        raise _mark(last or BudgetExceeded("no local level could run" if not attempts else "the ladder total budget is used up"),
                    "privacy" if reason == "privacy_stop" else reason)

    for level in levels:
        if level in CLOUD:
            if not attempts:   # no local level ran (none configured, or the judge level was skipped): nothing was checked
                stop("escalation_exhausted", None)
            code = attempts[-1]["error"]
            n = sum(1 for a in attempts if a["level"] == levels[levels.index(level) - 1]) or 1
            if sensitive:
                stop("privacy_stop", levels[levels.index(level) - 1])
            if over_total():
                stop("escalation_exhausted", levels[levels.index(level) - 1])
            prev = levels[levels.index(level) - 1]
            _log(tool, sensitive, prev, False, code, "escalated", 0, 0, escalated_to=level)
            return "escalate", {"escalate": level, "reason": f"{code} x{n}", "attempts": attempts}, None
        used_s, fails = spent.setdefault(level, [0.0, 0]), 0
        budget = policy.budget(level)
        while fails < policy.failures_per_level:
            if over_total():
                stop("escalation_exhausted", level)
            if used_s[0] >= budget["seconds"] or used_s[1] >= budget["tokens"]:
                err = BudgetExceeded(f"{level} level budget used up")
                last = err
                fails += 1
                attempts.append({"level": level, "error": err.code})
                _log(tool, sensitive, level, False, err.code, "budget", 0, 0)
                continue
            t0, k0 = clock(), usage()
            try:
                out, meta = attempt(level)
                if not allow_empty:
                    check_not_empty(out)
            except COUNTED as e:
                err = e
            else:
                dt, dk = clock() - t0, usage() - k0
                _log(tool, sensitive, level, True, None, "route" if not attempts else "escalated", dt, dk)
                return "ok", out, meta
            dt, dk = clock() - t0, usage() - k0
            used_s[0] += dt
            used_s[1] += dk
            last = err
            fails += 1
            attempts.append({"level": level, "error": err.code})
            _log(tool, sensitive, level, False, err.code, "check_failed", dt, dk)
    # ran out of configured levels without a cloud level to name
    stop("escalation_exhausted", levels[-1] if levels else None)
