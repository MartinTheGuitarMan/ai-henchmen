"""henchmen-sandbox --config <toml> {build <repo> | check [repo ...] | selftest [--repo <repo>]}

Operator commands for the worker's sandbox (a human or an Air session runs them; the worker never builds). `build` makes
the repo's image from its committed files at HEAD; `check` is read-only; `selftest` runs a known-bad snippet in a
container made exactly like a job's and exits non-zero unless everything bad was blocked.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from minions.config import read_config_file
from minions.errors import BadConfig, MinionError, WorkerBlocked, WorkerFailed
from . import sandbox as S


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="henchmen-sandbox", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="config file (default: MINION_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the image for a repo from its committed HEAD")
    b.add_argument("repo")
    c = sub.add_parser("check", help="read-only: profile, docker, images")
    c.add_argument("repos", nargs="*")
    t = sub.add_parser("selftest", help="known-bad snippet must be blocked")
    t.add_argument("--repo", help="use this repo's current image (default: the base image)")
    a = ap.parse_args(argv)
    try:
        path = a.config or os.environ.get("MINION_CONFIG", "").strip()
        if not path:
            raise BadConfig("no config: pass --config or set MINION_CONFIG")
        sb = S.parse_sandbox(read_config_file(path))
        if sb is None:
            raise BadConfig("no [sandbox] table in the config")
        if a.cmd == "build":
            print("built", S.build_image(sb, a.repo))
            return 0
        if a.cmd == "check":
            print(json.dumps(S.check(sb, [os.path.realpath(r) for r in a.repos]), indent=1))
            return 0
        res = S.selftest(sb, S.image_for(sb, os.path.realpath(a.repo)) if a.repo else None)
        print(json.dumps(res, indent=1))
        return 0 if res["ok"] else 1
    except (WorkerBlocked, WorkerFailed) as e:
        print(f"sandbox: {e.reason}", file=sys.stderr)
        return 3
    except MinionError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
