"""Bench-job launcher: one safe way to run a code-bench probe + grade as a background job.

Replaces the one-off shell scripts. Order of work: preflight -> memory guard -> smoke test -> probe (resumable, with a
no-progress watchdog) -> grade in the Mini sandbox under a VM lease -> DONE marker -> `launchctl remove <label>`.
Every failure writes <results>/STATUS.json, prints one line to stderr and exits non-zero. Nothing waits forever.

    uv run python scripts/bench_launcher.py --name qwen38-air --model "<ollama model>" --variant think_off \
        --ids all --ollama-url http://127.0.0.1:11435 --docker-host mini --label se.qwen38.air [--dry-run]

Exit codes: 0 done (or nothing to do), 2 preflight, 3 memory wait timed out, 4 smoke test, 5 stalled or task failed,
6 grading. Docs: docs/bench-launcher.md.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "bench"))

PATH_DIRS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
SMOKE_IDS = ["fix_chunked", "re_hex_color"]
DAY_FREE_PCT, NIGHT_FREE_PCT = 50, 15
EXIT_PREFLIGHT, EXIT_MEMORY, EXIT_SMOKE, EXIT_STALL, EXIT_GRADE = 2, 3, 4, 5, 6
DEFAULT_VM = "~/Code/skylink-station/scripts/vm.sh"


class Fail(Exception):
    def __init__(self, code: int, state: str, message: str):
        super().__init__(message)
        self.code, self.state, self.message = code, state, message


# ---------------------------------------------------------------- helpers
def set_path(env: dict | None = None) -> str:
    """launchd gives a bare PATH. Put the usual tool folders in front, explicitly."""
    env = os.environ if env is None else env
    rest = [p for p in env.get("PATH", "").split(":") if p and p not in PATH_DIRS]
    env["PATH"] = ":".join(PATH_DIRS + rest)
    return env["PATH"]


def is_night(now: dt.datetime | None = None) -> bool:
    h = (now or dt.datetime.now()).hour
    return h >= 22 or h < 7


def required_free_pct(now: dt.datetime | None = None) -> int:
    return NIGHT_FREE_PCT if is_night(now) else DAY_FREE_PCT


def parse_free_pct(text: str) -> int | None:
    m = re.search(r"free percentage:\s*(\d+)%", text)
    return int(m.group(1)) if m else None


def free_pct() -> int | None:
    r = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=30)
    return parse_free_pct(r.stdout)


def api(url: str, path: str, timeout: float = 10.0) -> dict:
    with urllib.request.urlopen(url.rstrip("/") + path, timeout=timeout) as r:
        return json.load(r)


def loaded_models(url: str) -> list[str]:
    return [m.get("name", "?") for m in api(url, "/api/ps").get("models", [])]


def model_present(url: str, model: str) -> bool:
    names = {m.get("name") for m in api(url, "/api/tags").get("models", [])}
    return model in names or (":" not in model.rsplit("/", 1)[-1] and model + ":latest" in names)


def read_rows(path: Path) -> list[dict]:
    rows = []
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass   # a half-written last line; never rewrite the file
    return rows


def write_status(results: Path | None, state: str, message: str, **extra) -> None:
    if results is None:
        return
    try:
        results.mkdir(parents=True, exist_ok=True)
        (results / "STATUS.json").write_text(json.dumps(
            {"state": state, "message": message, "time": dt.datetime.now().isoformat(timespec="seconds"), **extra}, indent=1) + "\n")
    except OSError:
        pass


def all_task_ids() -> list[str]:
    import code_tasks
    return [t["id"] for t in code_tasks.TASKS]


# ---------------------------------------------------------------- preflight
def check_criteria(results: Path) -> None:
    f = results / "criteria.md"
    if not f.is_file():
        raise Fail(EXIT_PREFLIGHT, "no_criteria", f"no criteria file {f}: write the pass/fail lines BEFORE the run")
    lines = f.read_text().splitlines()
    pat = lambda w: any(re.match(rf"\s*[-*]?\s*{w}\b", ln, re.I) for ln in lines)
    if not (pat("pass") and pat("fail")):
        raise Fail(EXIT_PREFLIGHT, "no_criteria", f"{f} needs at least one 'PASS: ...' and one 'FAIL: ...' line")


def check_results_dir(results: Path) -> None:
    root = (REPO / "bench" / "results").resolve()
    if root not in results.resolve().parents:
        raise Fail(EXIT_PREFLIGHT, "bad_results_dir", f"results must be inside {root} (not /tmp, a reboot wipes it)")


def preflight(args, results: Path, vm_cmd) -> None:
    """Fail loud, before any model call."""
    set_path()
    need = ["memory_pressure"] + (["launchctl"] if args.label else []) + (["ssh"] if args.docker_host else [])
    missing = [c for c in need if not shutil.which(c)]
    if missing:
        raise Fail(EXIT_PREFLIGHT, "path", f"not found on PATH {os.environ['PATH']}: {', '.join(missing)}")
    check_results_dir(results)
    check_criteria(results)
    try:
        present = model_present(args.ollama_url, args.model)
    except (OSError, ValueError) as e:
        raise Fail(EXIT_PREFLIGHT, "ollama_down", f"Ollama not reachable at {args.ollama_url}: {e}")
    if not present:
        raise Fail(EXIT_PREFLIGHT, "model_missing", f"model {args.model!r} is not in Ollama at {args.ollama_url}")
    if not args.no_grade:
        check_sandbox(args, vm_cmd, may_start_vm=True)


def check_sandbox(args, vm_cmd, may_start_vm: bool = False) -> None:
    import sandbox
    sb = sandbox.Sandbox(args.docker_host)
    try:
        sb.check()
    except sandbox.SandboxUnavailable as first:
        if not (may_start_vm and vm_cmd):
            raise Fail(EXIT_PREFLIGHT, "sandbox_down", f"sandbox not usable: {first}")
        # The VM is on demand on the night host; start it once, then look again.
        if vm_cmd("up").returncode != 0:
            raise Fail(EXIT_PREFLIGHT, "sandbox_down", f"sandbox not usable and vm.sh up failed: {first}")
        try:
            sb.check()
        except sandbox.SandboxUnavailable as e:
            raise Fail(EXIT_PREFLIGHT, "sandbox_down", f"sandbox not usable: {e}")


# ---------------------------------------------------------------- memory guard
def memory_ok(args) -> tuple[bool, str]:
    need = required_free_pct()
    busy = loaded_models(args.ollama_url)
    if busy:
        return False, f"models already loaded: {', '.join(busy)}"
    if args.no_memory_guard:
        return True, "memory guard off"
    got = free_pct()
    if got is None:
        return False, "could not read memory_pressure"
    return got >= need, f"{got}% free, need {need}% ({'night' if is_night() else 'day'})"


def wait_for_memory(args, results: Path, clock=time.time, sleep=time.sleep) -> None:
    deadline = clock() + args.memory_wait_min * 60
    while True:
        ok, why = memory_ok(args)
        if ok:
            return
        write_status(results, "waiting_memory", why)
        if clock() >= deadline:
            raise Fail(EXIT_MEMORY, "memory_timeout", f"gave up after {args.memory_wait_min} min: {why}")
        sleep(args.poll_s)


# ---------------------------------------------------------------- probing
def probe_one(args, tid: str, results: Path) -> subprocess.Popen:
    out = open(results / ".current.out", "w")
    err = open(results / f"{args.name}-{args.variant}.err", "a")
    env = dict(os.environ, OLLAMA_URL=args.ollama_url)
    return subprocess.Popen([sys.executable, str(REPO / "scripts/gemma_trial/probe.py"), args.model, tid, args.variant],
                            cwd=REPO, env=env, stdout=out, stderr=err)


def run_task(args, tid: str, results: Path, jsonl: Path, clock=time.time, sleep=time.sleep, busy_fn=None) -> dict:
    """One task in a child process. Watchdog: no row for stall_min minutes while Ollama holds no model, or for
    ceiling_min minutes whatever happens, is a stall."""
    busy_fn = busy_fn or (lambda: bool(loaded_models(args.ollama_url)))
    t0 = clock()
    proc = probe_one(args, tid, results)
    while proc.poll() is None:
        waited = clock() - t0
        if waited > args.ceiling_min * 60 or (waited > args.stall_min * 60 and not _safe(busy_fn)):
            proc.kill()
            proc.wait()
            raise Fail(EXIT_STALL, "stalled", f"no result row for {waited / 60:.0f} min on task {tid} "
                       f"(stall {args.stall_min} min idle, ceiling {args.ceiling_min} min)")
        sleep(min(args.poll_s, 5))
    text = (results / ".current.out").read_text().strip()
    try:
        row = json.loads(text.splitlines()[-1])
    except (ValueError, IndexError):
        raise Fail(EXIT_STALL, "task_failed", f"probe failed on {tid} (rc {proc.returncode}); see the .err file")
    with open(jsonl, "a") as f:     # append only
        f.write(json.dumps(row) + "\n")
    write_status(results, "running", f"done {tid}", task=tid)
    return row


def _safe(fn) -> bool:
    try:
        return bool(fn())
    except (OSError, ValueError):
        return False


def bad_smoke_row(row: dict) -> str | None:
    if row.get("done") == "length":
        return "finish=length"
    if not row.get("content_len"):
        return "empty content"
    return None


def probe_stage(args, results: Path, jsonl: Path, ids: list[str], run=run_task) -> None:
    done = {r["task"] for r in read_rows(jsonl) if r.get("variant") == args.variant}
    for tid in SMOKE_IDS:
        if tid in done:
            continue
        row = run(args, tid, results, jsonl)
        done.add(tid)
        why = bad_smoke_row(row)
        if why:
            raise Fail(EXIT_SMOKE, "smoke_failed", f"smoke task {tid}: {why}; nothing else was run")
    for tid in ids:
        if tid not in done:
            run(args, tid, results, jsonl)
            done.add(tid)


# ---------------------------------------------------------------- grading
def make_vm_cmd(args):
    """vm.sh runner. With --docker-host the VM lives on that machine, so vm.sh runs there over ssh (running it
    locally would start the wrong machine's VM). The lease is held by a `sleep` process on that host, because a
    lease is a pid and a local pid means nothing there."""
    script = os.path.expanduser(args.vm_script)
    if args.docker_host:
        host = args.docker_host
        remote_dir = "~/Code/skylink-station"
        holder = {"pid": None}
        def rvm(action: str) -> subprocess.CompletedProcess:
            pre = f"cd {remote_dir} && export PATH=$PATH:/opt/homebrew/bin && "
            if action == "lease":
                r = subprocess.run(["ssh", "-o", "BatchMode=yes", host, "nohup sleep 14400 >/dev/null 2>&1 & echo $!"],
                                   capture_output=True, text=True, timeout=60)
                if r.returncode != 0 or not r.stdout.strip().isdigit():
                    return r
                holder["pid"] = r.stdout.strip()
                cmd = pre + f"scripts/vm.sh lease {holder['pid']}"
            elif action == "unlease":
                if not holder["pid"]:
                    return subprocess.CompletedProcess([], 0, "", "")
                cmd = pre + f"scripts/vm.sh unlease {holder['pid']}; kill {holder['pid']}"
                holder["pid"] = None
            else:
                cmd = pre + f"scripts/vm.sh {action}"
            return subprocess.run(["ssh", "-o", "BatchMode=yes", host, cmd], capture_output=True, text=True, timeout=600)
        return rvm
    if not os.path.isfile(script):
        return None
    def vm(action: str) -> subprocess.CompletedProcess:
        a = [script, action] + ([str(os.getpid())] if action in ("lease", "unlease") else [])
        return subprocess.run(a, cwd=os.path.dirname(os.path.dirname(script)), capture_output=True, text=True, timeout=600)
    return vm


def grade_stage(args, results: Path, jsonl: Path, vm_cmd) -> None:
    graded = results / f"{args.name}-{args.variant}.graded"
    if graded.exists() and graded.stat().st_size:
        return      # never overwrite earlier grading
    if vm_cmd is None:
        raise Fail(EXIT_GRADE, "no_vm_script", f"{args.vm_script} not found; cannot lease the sandbox VM")
    write_status(results, "grading", "leasing the sandbox VM")
    if vm_cmd("up").returncode != 0:
        raise Fail(EXIT_GRADE, "vm_up_failed", "vm.sh up failed")
    vm_cmd("lease")
    try:
        check_sandbox(args, vm_cmd)
        with open(graded, "w") as out:
            r = subprocess.run([sys.executable, str(REPO / "scripts/gemma_trial/grade.py"), str(jsonl)], cwd=REPO,
                               stdout=out, stderr=subprocess.STDOUT, env=dict(os.environ, BENCH_DOCKER_HOST=args.docker_host or ""))
        if r.returncode != 0:
            raise Fail(EXIT_GRADE, "grade_failed", f"grade.py exited {r.returncode}; see {graded.name}")
    except Fail as e:
        if graded.exists() and not graded.stat().st_size:
            graded.unlink()
        raise e
    finally:
        vm_cmd("unlease")
        vm_cmd("down")      # lease-aware: stays up if another job still holds a lease


def unload_model(args) -> None:
    try:
        req = urllib.request.Request(args.ollama_url.rstrip("/") + "/api/generate",
                                     json.dumps({"model": args.model, "keep_alive": 0}).encode(), {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=60).read()
    except OSError:
        pass


# ---------------------------------------------------------------- main
def remaining(args, jsonl: Path, ids: list[str]) -> list[str]:
    done = {r["task"] for r in read_rows(jsonl) if r.get("variant") == args.variant}
    return [t for t in dict.fromkeys(SMOKE_IDS + ids) if t not in done]


def plan(args, results: Path, ids: list[str]) -> list[str]:
    jsonl = results / f"{args.name}-{args.variant}.jsonl"
    done = {r["task"] for r in read_rows(jsonl) if r.get("variant") == args.variant}
    todo = [t for t in SMOKE_IDS + ids if t not in done]
    todo = list(dict.fromkeys(todo))
    lines = [f"results dir : {results}", f"model       : {args.model} @ {args.ollama_url}",
             f"PATH        : {':'.join(PATH_DIRS)}:...",
             f"memory need : {required_free_pct()}% free ({'night' if is_night() else 'day'}), nothing loaded in ollama ps, wait max {args.memory_wait_min} min",
             f"watchdog    : stall {args.stall_min} min idle, ceiling {args.ceiling_min} min per task",
             f"smoke       : {', '.join(t for t in SMOKE_IDS if t in todo) or 'already done'}",
             f"to run      : {len(todo)} of {len(dict.fromkeys(SMOKE_IDS + ids))} tasks ({len(done)} already in {jsonl.name})",
             f"grading     : {'off' if args.no_grade else f'sandbox on {args.docker_host or 'local docker'}, lease via {args.vm_script}'}",
             f"last step   : {'launchctl remove ' + args.label if args.label else 'none (no --label)'}"]
    return lines


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True, help="run name; results go to bench/results/<date>-<name>/")
    p.add_argument("--model", required=True)
    p.add_argument("--variant", default="think_off")
    p.add_argument("--ids", default="all", help="comma list of task ids, or 'all'")
    p.add_argument("--ollama-url", default="http://127.0.0.1:11435")
    p.add_argument("--docker-host", default=None, help="ssh host of the sandbox (the Mini), or empty for local docker")
    p.add_argument("--date", default=dt.date.today().isoformat())
    p.add_argument("--results-dir", default=None, help="override; must still be inside bench/results")
    p.add_argument("--label", default=None, help="launchd label to `launchctl remove` as the last step")
    p.add_argument("--vm-script", default=DEFAULT_VM)
    p.add_argument("--stall-min", type=float, default=30)
    p.add_argument("--ceiling-min", type=float, default=120)
    p.add_argument("--memory-wait-min", type=float, default=60)
    p.add_argument("--poll-s", type=float, default=30)
    p.add_argument("--no-memory-guard", action="store_true", help="skip memory_pressure (still needs nothing loaded)")
    p.add_argument("--no-grade", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing, call no model")
    return p


def run(args) -> int:
    results = Path(args.results_dir) if args.results_dir else REPO / "bench" / "results" / f"{args.date}-{args.name}"
    ids = all_task_ids() if args.ids == "all" else args.ids.split(",")
    if args.dry_run:
        print("\n".join(["DRY RUN (nothing is started or changed)"] + plan(args, results, ids)))
        for step in ("preflight", "memory guard", "smoke test", "probe (resume)", "grade under VM lease", "DONE marker", "launchctl remove"):
            print(" -", step)
        return 0
    vm_cmd = None
    try:
        if (results / "DONE").exists():
            print(f"{results / 'DONE'} exists: nothing to do")
            return 0
        vm_cmd = make_vm_cmd(args)
        preflight(args, results, vm_cmd)
        jsonl = results / f"{args.name}-{args.variant}.jsonl"
        if remaining(args, jsonl, ids):
            wait_for_memory(args, results)
        probe_stage(args, results, jsonl, ids)
        unload_model(args)
        if not args.no_grade:
            grade_stage(args, results, jsonl, vm_cmd)
        (results / "DONE").write_text("DONE\n")
        write_status(results, "done", "all stages finished")
        return 0
    except Fail as e:
        write_status(results, e.state, e.message)
        print(f"bench_launcher: {e.state}: {e.message}", file=sys.stderr)
        return e.code
    finally:
        if args.label and not args.dry_run:      # launchctl submit restarts a job after it exits
            subprocess.run(["launchctl", "remove", args.label], capture_output=True)


def main() -> None:
    sys.exit(run(build_parser().parse_args()))


if __name__ == "__main__":
    main()
