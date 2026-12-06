"""Hosts and lanes as data (stage 2 subset of docs/orchestration-design.md).

Config file (TOML or JSON, read with `minions.config.read_config_file`):

    [queue]                               # where the adapter keeps things; both keys required to use the queue
    pueue_config = "<path to the pueue config file>"
    state_dir    = "<directory for job records and handoff files>"
    pueue_bin    = "pueue"                # optional, a command name or path without spaces

    [hosts.host-a]
    reach = "local"                       # or "ssh:<alias>": the alias is data, letters, digits and '-' only
    memory_gb = 24
    sandbox = false

    [hosts.host-a.lanes.lane-a]           # a lane is a pueue group
    parallel = 2
    runner = ["worker-run"]               # fixed argv; the handoff file path is appended, nothing else
    allows = ["low", "personal"]          # privacy classes this lane may take (default: only "low")
    models = ["small-coder"]              # optional: if set, a job's needs.model must be listed
    windows = { day = {window = "07:00-22:00", parallel = 1}, night = {window = "22:00-07:00", parallel = 3} }
    priority_holder = {lane = "lane-b", cap = 1}   # while lane-b has a running job, this lane is capped to 1

No machine name appears in code; adding a host or lane is a config entry.
"""
from __future__ import annotations

import re
from datetime import datetime, time

from minions.config import read_config_file
from minions.errors import BadConfig, HandoffRefused
from .handoff import LANE, PRIVACY

ALIAS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
ARG = re.compile(r"^[A-Za-z0-9_./=:@+-]{1,200}$")    # runner words: no spaces, quotes or shell metacharacters
WINDOW = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")
_HOST_KEYS = {"reach", "memory_gb", "sandbox", "lanes"}
_LANE_KEYS = {"parallel", "runner", "allows", "models", "windows", "priority_holder"}


def _bad(msg: str):
    return BadConfig(msg)


def _par(v, where: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 64:
        raise _bad(f"{where}: parallel must be an integer 1-64 (pueue treats 0 as unlimited)")
    return v


def _hm(h: str, m: str, where: str) -> time:
    if int(h) > 24 or int(m) > 59 or (h == "24" and m != "00"):
        raise _bad(f"{where}: bad time")
    return time(0, 0) if h == "24" else time(int(h), int(m))


def parse_window(text, where: str) -> tuple:
    m = WINDOW.match(text) if isinstance(text, str) else None
    if not m:
        raise _bad(f"{where}: window must look like '07:00-22:00'")
    return _hm(m[1], m[2], where), _hm(m[3], m[4], where)


def in_window(now: time, win: tuple) -> bool:
    a, b = win
    if a == b:
        return True                     # '00:00-24:00' and '00:00-00:00' mean the whole day
    return a <= now < b if a < b else (now >= a or now < b)


def parse_queue(raw: dict) -> dict:
    q = raw.get("queue")
    if not isinstance(q, dict):
        raise _bad("[queue] table missing: it needs pueue_config and state_dir")
    extra = set(q) - {"pueue_config", "state_dir", "pueue_bin"}
    if extra:
        raise _bad(f"[queue]: unknown key(s) {sorted(extra)}")
    for k in ("pueue_config", "state_dir"):
        if not isinstance(q.get(k), str) or not q[k].strip() or "\0" in q[k]:
            raise _bad(f"[queue]: {k} must be a path")
    b = q.get("pueue_bin", "pueue")
    if not isinstance(b, str) or not ARG.match(b):
        raise _bad("[queue]: pueue_bin must be a command name or path without spaces")
    return {"pueue_config": q["pueue_config"], "state_dir": q["state_dir"], "pueue_bin": b}


def parse_hosts(raw: dict) -> dict:
    """Validate the `hosts` table. Returns {lane: lane_dict} where each lane carries its host's facts. Raises BadConfig."""
    hosts = raw.get("hosts")
    if not isinstance(hosts, dict) or not hosts:
        raise _bad("hosts table missing or empty")
    lanes: dict = {}
    for hname, h in hosts.items():
        if not HOST.match(str(hname)):
            raise _bad(f"host name {hname!r}: letters, digits, '_' and '-' only")
        if not isinstance(h, dict) or set(h) - _HOST_KEYS:
            raise _bad(f"host {hname}: must be a table with keys {sorted(_HOST_KEYS)}")
        reach = h.get("reach", "local")
        alias = None
        if reach != "local":
            if not isinstance(reach, str) or not reach.startswith("ssh:") or not ALIAS.match(reach[4:]):
                raise _bad(f"host {hname}: reach must be 'local' or 'ssh:<alias>' (alias: letters, digits, '-')")
            alias = reach[4:]
        mem = h.get("memory_gb")
        if mem is not None and (isinstance(mem, bool) or not isinstance(mem, (int, float)) or mem <= 0):
            raise _bad(f"host {hname}: memory_gb must be a positive number")
        sandbox = h.get("sandbox", False)
        if not isinstance(sandbox, bool):
            raise _bad(f"host {hname}: sandbox must be true or false")
        hl = h.get("lanes")
        if not isinstance(hl, dict) or not hl:
            raise _bad(f"host {hname}: needs at least one lane")
        for lname, ln in hl.items():
            lanes[lname] = _lane(hname, lname, ln, alias, mem, sandbox, lanes)
    for lname, ln in lanes.items():
        ph = ln["priority_holder"]
        if ph and (ph["lane"] not in lanes or ph["lane"] == lname):
            raise _bad(f"lane {lname}: priority_holder must name another configured lane")
    return lanes


def _lane(hname, lname, ln, alias, mem, sandbox, seen) -> dict:
    where = f"lane {lname}"
    if not isinstance(lname, str) or not LANE.match(lname):
        raise _bad(f"{where}: name must be lowercase letters, digits and '-'")
    if lname in seen:
        raise _bad(f"{where}: lane names must be unique across hosts")
    if not isinstance(ln, dict) or set(ln) - _LANE_KEYS:
        raise _bad(f"{where}: unknown key(s) {sorted(set(ln) - _LANE_KEYS) if isinstance(ln, dict) else ''}")
    runner = ln.get("runner")
    if not isinstance(runner, list) or not runner or any(not isinstance(x, str) or not ARG.match(x) for x in runner):
        raise _bad(f"{where}: runner must be a non-empty list of plain words (no spaces or shell characters)")
    allows = ln.get("allows", ["low"])
    if not isinstance(allows, list) or not allows or any(x not in PRIVACY for x in allows):
        raise _bad(f"{where}: allows must list privacy classes from {PRIVACY}")
    models = ln.get("models")
    if models is not None and (not isinstance(models, list) or any(not isinstance(x, str) or not x for x in models)):
        raise _bad(f"{where}: models must be a list of names")
    windows = {}
    for wname, w in (ln.get("windows") or {}).items():
        if wname not in ("day", "night") or not isinstance(w, dict) or set(w) != {"window", "parallel"}:
            raise _bad(f"{where}: windows holds 'day' and 'night', each {{window, parallel}}")
        windows[wname] = {"window": parse_window(w["window"], f"{where} {wname}"), "text": w["window"],
                          "parallel": _par(w["parallel"], f"{where} {wname}")}
    ph = ln.get("priority_holder")
    if ph is not None:
        if not isinstance(ph, dict) or set(ph) != {"lane", "cap"} or not isinstance(ph["lane"], str):
            raise _bad(f"{where}: priority_holder must be {{lane, cap}}")
        _par(ph["cap"], f"{where} priority_holder cap")
    return {"name": lname, "host": hname, "ssh": alias, "memory_gb": mem, "sandbox": sandbox,
            "parallel": _par(ln.get("parallel"), where), "runner": list(runner), "allows": list(allows),
            "models": models, "windows": windows, "priority_holder": ph}


def load(path: str) -> dict:
    return parse_hosts(read_config_file(path))


def effective_parallel(lane: dict, now: time, holder_running: int = 0) -> tuple:
    """(parallel limit, reasons) for a lane at a time of day. A window narrows or widens the base limit; a priority
    holder with running work caps it. Plain code, so `plan` and the adapter always agree."""
    n, why = lane["parallel"], [f"base limit {lane['parallel']}"]
    for wname, w in lane["windows"].items():
        if in_window(now, w["window"]):
            n, why = w["parallel"], [f"{wname} window {w['text']} sets {w['parallel']}"]
            break
    else:
        if lane["windows"]:
            why.append("no window matches this time, base limit used")
    ph = lane["priority_holder"]
    if ph and holder_running > 0 and ph["cap"] < n:
        n = ph["cap"]
        why.append(f"capped to {n} while lane {ph['lane']} runs {holder_running} job(s)")
    elif ph:
        why.append(f"no cap: lane {ph['lane']} is idle" if holder_running == 0 else f"cap {ph['cap']} not below {n}")
    return n, why


def check_fit(lane: dict, h: dict) -> None:
    """Does this handoff fit this lane? Raises HandoffRefused with the reason. Not the privacy gate: an extra,
    fail-closed check on top of it (a lane takes only the privacy classes it lists)."""
    if h["privacy_class"] not in lane["allows"]:
        raise HandoffRefused(f"lane {lane['name']} does not take privacy_class {h['privacy_class']}")
    n = h.get("needs", {})
    if n.get("sandbox") and not lane["sandbox"]:
        raise HandoffRefused(f"lane {lane['name']} is on a host without a sandbox")
    if n.get("mem_gb") is not None and lane["memory_gb"] is not None and n["mem_gb"] > lane["memory_gb"]:
        raise HandoffRefused(f"needs {n['mem_gb']} GB, host has {lane['memory_gb']} GB")
    if n.get("model") and lane["models"] is not None and n["model"] not in lane["models"]:
        raise HandoffRefused(f"lane {lane['name']} does not list model {n['model']}")


def parse_time(text: str | None) -> time:
    if text is None:
        return datetime.now().time()
    m = re.match(r"^(\d{2}):(\d{2})$", text)
    if not m:
        raise _bad("time must look like 'HH:MM'")
    return _hm(m[1], m[2], "time")


def plan(lanes: dict, handoffs: list, now: time, active: dict | None = None) -> list:
    """Dry run, no queue and no pueue call: for each validated handoff, in order, where it would run and why.
    `active` is {lane: running jobs}, used for priority holders. Returns one dict per job."""
    active = active or {}
    used: dict = {}
    out = []
    for h in handoffs:
        ln = lanes.get(h["lane"])
        if ln is None:
            out.append({"id": h["id"], "lane": h["lane"], "host": None, "verdict": "refused",
                        "why": [f"no lane named {h['lane']}"]})
            continue
        try:
            check_fit(ln, h)
        except HandoffRefused as e:
            out.append({"id": h["id"], "lane": ln["name"], "host": ln["host"], "verdict": "refused",
                        "why": [str(e).split(": ", 1)[-1]]})
            continue
        n, why = effective_parallel(ln, now, active.get(ln["priority_holder"]["lane"], 0) if ln["priority_holder"] else 0)
        waits = [a for a in h.get("after", []) if a in {o["id"] for o in out}]
        slot = used.get(ln["name"], 0)
        used[ln["name"]] = slot + 1
        if waits:
            verdict = "waits"
            why.append("after " + ", ".join(waits))
        elif slot >= n:
            verdict = "waits"
            why.append(f"all {n} slot(s) of the lane are taken by earlier jobs")
        else:
            verdict = "runs now"
            why.append(f"slot {slot + 1} of {n}")
        if h.get("after") and not waits:
            why.append("after " + ", ".join(h["after"]) + " (queued earlier)")
        out.append({"id": h["id"], "lane": ln["name"], "host": ln["host"], "verdict": verdict, "why": why})
    return out


def check_report(lanes: dict) -> list:
    """Lines for `check`: one per lane."""
    out = []
    for ln in lanes.values():
        reach = f"ssh:{ln['ssh']}" if ln["ssh"] else "local"
        wins = ", ".join(f"{k} {w['text']}={w['parallel']}" for k, w in ln["windows"].items()) or "none"
        ph = f", priority_holder {ln['priority_holder']['lane']} cap {ln['priority_holder']['cap']}" if ln["priority_holder"] else ""
        out.append(f"{ln['name']}: host {ln['host']} ({reach}), parallel {ln['parallel']}, windows {wins}, "
                   f"allows {','.join(ln['allows'])}{ph}")
    return out
