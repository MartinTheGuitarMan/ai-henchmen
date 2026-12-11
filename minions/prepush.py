"""Pre-push check for public repos: `henchmen-scan`, run by a git pre-push hook.

Two layers, as the hub rules say. The strict patterns below decide: a hit blocks the push. `scan_diff` (patterns
plus a local model) is a second pair of eyes: it only reports, and it never blocks, so a model that is down or wrong
cannot hold a push hostage. The strict patterns read only what the push adds (added lines and commit messages),
through `gitdiff.read_range`."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

from . import gitdiff
from .errors import MinionError

ZERO = "0" * 40
# Each pattern is narrow on purpose: a false block costs a bypass, and a loose rule teaches people to bypass.
STRICT = [
    ("personal path", re.compile(r"/(?:Users|home)/[A-Za-z][A-Za-z0-9._-]*/")),
    ("token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_-]{24,}|"
                         r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")),
]
# addresses that are meant to be public: GitHub no-reply, the model attribution line, and documentation domains
_OK_DOMAINS = ("example.com", "example.org", "example.net", "localhost")
SECRET_FILE = re.compile(r"(?:^|/)(?:\.env(?!\.example)(?:\.[^/]*)?|id_rsa|id_ed25519|[^/]+\.pem)$")


def _email_ok(addr: str) -> bool:
    low = addr.lower()
    domain = low.rsplit("@", 1)[-1]
    return (low == "noreply@anthropic.com" or domain == "users.noreply.github.com"
            or domain in _OK_DOMAINS or domain.endswith((".example", ".invalid")))


def strict_hits(rng: gitdiff.Range) -> list[dict]:
    hits = []
    for unit in rng.files + rng.messages:
        if SECRET_FILE.search(unit.label):
            hits.append({"kind": "secret file", "where": unit.label, "text": unit.label})
        for line_no, text in unit.lines:
            for kind, rx in STRICT:
                for m in rx.finditer(text):
                    if kind == "email" and _email_ok(m.group(0)):
                        continue
                    where = f"{unit.label}:{line_no}" if line_no is not None else unit.label
                    hits.append({"kind": kind, "where": where, "text": m.group(0)[:60]})
    return hits


def _git(folder: str, *args: str) -> str:
    r = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, timeout=30)
    return r.stdout.strip() if r.returncode == 0 else ""


def ranges_from_stdin(folder: str, lines) -> list[tuple[str, str]]:
    """The pre-push stdin lines `<local ref> <local sha> <remote ref> <remote sha>` as (name, range) pairs.
    Deletions are skipped. A new branch is compared with origin/main; with no origin/main there is nothing safe
    to compare with, so the caller is told to scan by hand."""
    out = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        _, local_sha, remote_ref, remote_sha = parts
        if local_sha == ZERO:
            continue
        base = remote_sha
        if remote_sha == ZERO:
            base = _git(folder, "rev-parse", "--verify", "-q", "origin/main")
            if not base:
                out.append((remote_ref, ""))
                continue
        out.append((remote_ref, f"{base}..{local_sha}"))
    return out


def advisory(folder: str, spec: str) -> list[str]:
    """scan_diff over the range. Returns report lines; never raises."""
    try:
        from . import tools
        from .config import Roster
        res = tools.scan_diff(Roster.from_env(), folder, spec)
    except MinionError as e:
        return [f"  scan_diff unavailable ({getattr(e, 'code', 'error')}); the strict patterns above still ran"]
    except Exception as e:   # the second pair of eyes must not break a push
        return [f"  scan_diff unavailable ({type(e).__name__})"]
    out = []
    for ch in res.get("chunks", []):
        for sp in ch.get("spans", []):
            if sp.get("kind") == "email" and _email_ok(sp.get("text", "")):
                continue
            out.append(f"  flagged by {sp.get('by', '?')}: {sp.get('kind')} {sp.get('text', '')[:40]!r} at {sp.get('where')}")
    if not res.get("complete", True):
        out.append("  scan_diff did not cover everything (failed chunks or skipped files)")
    return out


def check(folder: str, spec: str, model: bool = True, say=print) -> int:
    rng = gitdiff.read_range(folder, spec)
    hits = strict_hits(rng)
    say(f"henchmen-scan: {spec.split('..')[0][:8]}..{spec.split('..')[1][:8]}: {rng.commits} commits, {len(rng.files)} files")
    for h in hits:
        say(f"  BLOCK {h['kind']}: {h['text']!r} at {h['where']}")
    if model:
        for line in advisory(folder, spec):
            say(line)
    if hits:
        say("henchmen-scan: push blocked. Fix the lines above. `git push --no-verify` skips this check and needs the owner's say-so.")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="henchmen-scan", description="Pre-push check for public repos.")
    ap.add_argument("--repo", default=".", help="the work tree to scan (default: current folder)")
    ap.add_argument("--range", help="BASE..HEAD to scan; with no range, read git's pre-push lines from stdin")
    ap.add_argument("--no-model", action="store_true", help="strict patterns only; skip scan_diff")
    a = ap.parse_args(argv)
    if a.range:
        targets = [("range", a.range)]
    else:
        targets = ranges_from_stdin(a.repo, sys.stdin.read().splitlines())
    rc = 0
    for name, spec in targets:
        if not spec:
            print(f"henchmen-scan: {name} is a new branch and there is no origin/main to compare with: scan it by hand "
                  "(whole history) before pushing", file=sys.stderr)
            rc = 1
            continue
        try:
            rc |= check(a.repo, spec, model=not a.no_model, say=lambda s: print(s, file=sys.stderr))
        except MinionError as e:
            print(f"henchmen-scan: could not read {spec}: {e}", file=sys.stderr)
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
