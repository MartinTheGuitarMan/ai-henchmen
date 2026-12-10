"""henchmen-night --config <file>: run the oldest approved job, if any."""
from __future__ import annotations

import argparse
import signal
import sys

from . import runner


def _terminate(signum, frame):
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="henchmen-night", description=__doc__)
    p.add_argument("--config", required=True)
    args = p.parse_args(argv)
    signal.signal(signal.SIGTERM, _terminate)   # so the model server is stopped on the way out
    result = runner.run_once(runner.settings(args.config))
    print(result or "nothing to run")
    return 0 if result in (None, "done", "busy") else 1


if __name__ == "__main__":
    sys.exit(main())
