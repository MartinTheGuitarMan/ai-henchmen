"""henchmen-queue: submit, status, result, plan, check. Config from --config or MINION_CONFIG."""
from __future__ import annotations

import argparse
import json
import os
import sys

from minions.config import read_config_file
from minions.errors import BadConfig, MinionError
from . import handoff as H
from . import hosts as HO
from .queue import Queue, format_plan


def _config_path(a) -> str:
    p = a.config or os.environ.get("MINION_CONFIG", "").strip()
    if not p:
        raise BadConfig("no config: pass --config or set MINION_CONFIG")
    return p


def _load_json(path: str):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise H.HandoffInvalid(f"cannot read {path}: {e}") from e


def run(a) -> int:
    path = _config_path(a)
    if a.cmd == "check":
        raw = read_config_file(path)
        lanes = HO.parse_hosts(raw)
        HO.parse_queue(raw)
        print(f"ok: {len(lanes)} lane(s)")
        print(*HO.check_report(lanes), sep="\n")
        return 0
    if a.cmd == "plan":
        lanes = HO.parse_hosts(read_config_file(path))
        active = {}
        for item in a.active or []:
            name, _, n = item.partition("=")
            active[name] = int(n or 1)
        hs = [H.validate_handoff(_load_json(f)) for f in a.handoffs]
        if not hs:
            print(*HO.check_report(lanes), sep="\n")
            return 0
        print(*format_plan(HO.plan(lanes, hs, HO.parse_time(a.at), active)), sep="\n")
        return 0
    q = Queue.from_config(path)
    if a.cmd == "submit":
        rec = q.submit(_load_json(a.handoff))
        print(f"queued {rec['handoff']['id']} on lane {rec['handoff']['lane']} (pueue task {rec['pueue_id']})")
    elif a.cmd == "status":
        for s in q.status(a.id):
            print(f"{s['id']}\t{s['lane']}\t{s['state']}")
    else:
        print(json.dumps(q.result(a.id), indent=1))
    return 0


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="henchmen-queue", description="Handoff queue over pueue (docs/queue-and-handoffs.md)")
    ap.add_argument("--config", help="config file (default: MINION_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="validate the hosts and queue tables; no pueue call")
    p = sub.add_parser("plan", help="dry run: where each handoff would run and why; no pueue call")
    p.add_argument("handoffs", nargs="*")
    p.add_argument("--at", help="time of day HH:MM (default: now)")
    p.add_argument("--active", action="append", metavar="LANE[=N]", help="pretend this lane has N running jobs")
    s = sub.add_parser("submit", help="validate a handoff and queue it")
    s.add_argument("handoff")
    t = sub.add_parser("status", help="state of one or all jobs; finished jobs get their result checked")
    t.add_argument("id", nargs="?")
    r = sub.add_parser("result", help="print the checked result form of a finished job")
    r.add_argument("id")
    try:
        return run(ap.parse_args(argv))
    except MinionError as e:
        print(e, file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"bad argument: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
