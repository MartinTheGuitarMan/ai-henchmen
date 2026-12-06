"""A thin, validated layer over the pueue task queue (https://github.com/Nukesor/pueue, v4).

pueue is the engine: groups are our lanes, group parallelism is the lane limit, `--after` carries dependencies and
`pueue status --json` is the state we read back. This module only (1) validates a handoff and refuses what the
ladder forbids, (2) calls pueue through a fixed argument list with no shell and an explicit `-c <config>`, (3) keeps
one small record per job, (4) checks the worker's result form and writes it to `results_to`, and (5) adds one text-free
ledger row per finished job through `ledger.row()`.

Handoff text never reaches a command line: pueue is given the runner words from config plus the path of the stored
handoff file, and every word is checked against a plain character set (the remote shell of an ssh lane would see them).
Remote lanes use `ssh -o BatchMode=yes <alias> ...`; the alias comes from config and is validated there. The remote
side must see the same state directory (shared or synced); keeping it in sync is not built.
"""
from __future__ import annotations

import json
import os
import subprocess
import time as _time
from datetime import datetime, time
from pathlib import Path

from minions import ledger
from minions.errors import HandoffInvalid, HandoffRefused, QueueError, ResultRejected
from . import handoff as H
from . import hosts as HO

TIMEOUT_S = 30
STATES = ("queued", "running", "paused", "done", "failed")


def map_state(status) -> tuple:
    """pueue v4 task status -> (our state, detail). Tolerant of the string and the single-key object forms."""
    name, body = (status, {}) if isinstance(status, str) else next(iter(status.items()), ("", {}))
    body = body if isinstance(body, dict) else {}
    if name == "Done":
        res = body.get("result")
        if res == "Success":
            return "done", "success"
        if res == "DependencyFailed":
            return "failed", "dependency_failed"
        return "failed", "killed" if res == "Killed" else "exit_error"
    if name == "Running":
        return "running", ""
    if name == "Paused":
        return "paused", ""
    if name in ("Queued", "Stashed", "Locked"):
        return "queued", name.lower()
    raise QueueError(f"unknown pueue task status {name!r}")


class Queue:
    def __init__(self, lanes: dict, queue_cfg: dict, now=None):
        self.lanes = lanes
        self.bin = queue_cfg["pueue_bin"]
        self.pcfg = str(Path(queue_cfg["pueue_config"]).expanduser())
        self.state = Path(queue_cfg["state_dir"]).expanduser().resolve()
        self._now = now or (lambda: _time.time())

    @classmethod
    def from_config(cls, path: str, now=None) -> "Queue":
        from minions.config import read_config_file
        raw = read_config_file(path)
        return cls(HO.parse_hosts(raw), HO.parse_queue(raw), now)

    # ---- pueue calls: fixed argument list, no shell ----
    def _pueue(self, args: list) -> str:
        argv = [self.bin, "-c", self.pcfg, *[str(a) for a in args]]
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT_S, shell=False, stdin=subprocess.DEVNULL)
        except FileNotFoundError as e:
            raise QueueError("pueue is not installed or pueue_bin is wrong") from e
        except subprocess.TimeoutExpired as e:
            raise QueueError(f"pueue {args[0]} timed out") from e
        if p.returncode != 0:
            raise QueueError(f"pueue {args[0]} failed: {p.stderr.strip()[:200]}")
        return p.stdout

    def _status_json(self) -> dict:
        try:
            s = json.loads(self._pueue(["status", "--json"]))
        except ValueError as e:
            raise QueueError("pueue status --json returned something that is not JSON") from e
        if not isinstance(s, dict) or not isinstance(s.get("tasks", {}), dict):
            raise QueueError("unexpected pueue status shape")
        return s

    def _running_in(self, status: dict, lane: str) -> int:
        return sum(1 for t in status["tasks"].values()
                   if t.get("group") == lane and map_state(t["status"])[0] == "running")

    def sync_groups(self, status: dict | None = None, at: time | None = None) -> dict:
        """Create a pueue group per lane and set its parallelism (window and priority holder applied)."""
        status = status or self._status_json()
        at = at or datetime.fromtimestamp(self._now()).time()
        have = status.get("groups", {})
        for ln in self.lanes.values():
            if ln["name"] not in have:
                self._pueue(["group", "add", ln["name"]])
                have[ln["name"]] = {}
            ph = ln["priority_holder"]
            n, _ = HO.effective_parallel(ln, at, self._running_in(status, ph["lane"]) if ph else 0)
            if have[ln["name"]].get("parallel_tasks") != n:
                self._pueue(["parallel", "-g", ln["name"], n])
        return status

    # ---- job records ----
    def _rec_path(self, jid: str) -> Path:
        if not H.ID.match(jid):
            raise HandoffInvalid("bad job id")
        return self.state / "jobs" / f"{jid}.json"

    def _load(self, jid: str) -> dict:
        p = self._rec_path(jid)
        if not p.is_file():
            raise QueueError(f"no job {jid!r}")
        return json.loads(p.read_text())

    def _save(self, rec: dict) -> None:
        p = self._rec_path(rec["handoff"]["id"])
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, indent=1))
        os.replace(tmp, p)

    def _command(self, ln: dict, hpath: str) -> list:
        words = [*ln["runner"], hpath]
        if not all(HO.ARG.match(w) for w in words):
            raise QueueError("the state directory path has characters that are not allowed in a command word")
        return ["ssh", "-o", "BatchMode=yes", ln["ssh"], *words] if ln["ssh"] else words

    # ---- the four operations ----
    def submit(self, raw) -> dict:
        h = H.enforce_ladder(H.validate_handoff(raw))
        ln = self.lanes.get(h["lane"])
        if ln is None:
            raise HandoffRefused(f"no lane named {h['lane']}")
        HO.check_fit(ln, h)
        if self._rec_path(h["id"]).exists():
            raise HandoffInvalid(f"job id {h['id']} was already submitted")
        deps = []
        for a in h["after"]:
            if not self._rec_path(a).exists():
                raise HandoffInvalid(f"after names an unknown job {a!r}")
            deps.append(self._load(a)["pueue_id"])
        hpath = self.state / "handoffs" / f"{h['id']}.json"
        hpath.parent.mkdir(parents=True, exist_ok=True)
        cmd = self._command(ln, str(hpath))
        status = self.sync_groups()
        hpath.write_text(json.dumps(h, indent=1))
        args = ["add", "-g", ln["name"], "-l", h["id"], "--print-task-id"]
        if deps:
            args += ["--after", *deps]
        out = self._pueue([*args, "--", *cmd])
        try:
            pid = int(out.strip().splitlines()[-1])
        except (ValueError, IndexError) as e:
            raise QueueError("pueue add did not print a task id") from e
        rec = {"handoff": h, "pueue_id": pid, "submitted_ts": self._now(), "final": False}
        self._save(rec)
        return rec

    def _task(self, status: dict, rec: dict) -> dict:
        t = status["tasks"].get(str(rec["pueue_id"]))
        if t is None:
            raise QueueError(f"pueue has no task {rec['pueue_id']} (was it removed?)")
        return t

    def _ids(self) -> list:
        d = self.state / "jobs"
        return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []

    def status(self, jid: str | None = None) -> list:
        """State of one or all jobs. Finished jobs get their result checked and their ledger row, once."""
        st = self.sync_groups()
        out = []
        for i in ([jid] if jid else self._ids()):
            rec = self._load(i)
            state, detail = map_state(self._task(st, rec)["status"])
            if state in ("done", "failed") and not rec["final"]:
                rec = self._finalize(rec, state, detail)
            out.append({"id": i, "lane": rec["handoff"]["lane"], "state": state if not rec["final"] else
                        rec["outcome"], "pueue_id": rec["pueue_id"]})
        return out

    def result(self, jid: str) -> dict:
        rec = self._load(jid)
        if not rec["final"]:
            self.status(jid)
            rec = self._load(jid)
        if not rec["final"]:
            raise QueueError(f"job {jid} has not finished")
        return json.loads(Path(rec["handoff"]["results_to"]).read_text())

    def _finalize(self, rec: dict, state: str, detail: str) -> dict:
        h = rec["handoff"]
        rp = Path(h["results_to"])
        outcome, err = "done", None
        res = None
        if rp.is_file():
            try:
                res = H.validate_result(json.loads(rp.read_text()), h)
            except (ValueError, ResultRejected) as e:
                err = "MINION_RESULT_REJECTED"
                os.replace(rp, rp.with_name(rp.name + ".rejected"))
        else:
            err = "no_result"
        if res is not None and state == "failed" and res["status"] == "done":
            res, err = None, "pueue_failed"    # the process failed: a "done" claim cannot stand
        if res is None:
            why = {"MINION_RESULT_REJECTED": "its result failed the result check",
                   "no_result": "the worker wrote no result", "pueue_failed": "the worker process failed"}[err]
            if detail == "dependency_failed":
                err, why = "dependency_failed", "a job it waits for failed"
            res = H.failed_result(h, why)
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(json.dumps(res, indent=1))
        if res["status"] != "done":
            outcome, err = "failed", err or f"job_{res['status']}"
        else:
            outcome = "done"
        rec.update(final=True, outcome=outcome)
        self._save(rec)
        ok = err is None
        ledger.row("call", what="queue_job", task_class="code" if H.is_code(h) else "task",
                   sensitive=h["privacy_class"] != "low", worker=h["lane"], host=self.lanes[h["lane"]]["host"],
                   check={"passed": ok, "kind": err}, why="route" if ok else "error", error=err,
                   latency_s=round(max(0.0, self._now() - rec["submitted_ts"]), 1))
        return rec


def format_plan(rows: list) -> list:
    return [f"{r['id']}: {r['verdict']} on lane {r['lane']}" + (f" (host {r['host']})" if r["host"] else "")
            + " because " + "; ".join(r["why"]) for r in rows]
