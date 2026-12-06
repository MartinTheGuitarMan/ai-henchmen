"""henchmen-worker --config <toml> <handoff.json>: the lane runner the queue calls with the handoff path last."""
from __future__ import annotations

import argparse
import json
import os
import sys

from minions.config import read_config_file
from minions.errors import BadConfig, MinionError
from . import hosts as HO
from . import worker as W


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="henchmen-worker", description="Run one handoff with headless Claude Code")
    ap.add_argument("--config", help="config file (default: MINION_CONFIG)")
    ap.add_argument("handoff")
    a = ap.parse_args(argv)
    try:
        path = a.config or os.environ.get("MINION_CONFIG", "").strip()
        if not path:
            raise BadConfig("no config: pass --config or set MINION_CONFIG")
        raw = read_config_file(path)
        cfg = W.parse_worker(raw)
        lanes = HO.parse_hosts(raw) if "hosts" in raw else None
        try:
            with open(a.handoff) as f:
                handoff = json.load(f)
        except (OSError, ValueError) as e:
            print(f"cannot read handoff: {e}", file=sys.stderr)
            return 1
        return W.run(cfg, handoff, lanes)
    except MinionError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
