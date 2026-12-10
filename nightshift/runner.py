"""Picks the oldest job, starts the model server, runs the agent, always writes a status file, stops the server.

Host-agnostic: keeping the machine awake and scheduling belong to the host layer (nightshift/host/).
The runner does not sandbox the agent; the configured agent command must do that (docs/night-shift.md).
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from minions.config import read_config_file

from . import job as jobs

FOLDERS = ("inbox", "running", "outbox", "failed")


@dataclass(frozen=True)
class Model:
    server: list[str]
    ready_url: str
    base_url: str
    model_name: str
    start_timeout_s: float


@dataclass(frozen=True)
class Settings:
    root: Path
    work_root: Path
    input_roots: list[Path]
    approver: str
    agent: list[str]
    models: dict[str, Model]


def _path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def settings(config_path: str) -> Settings:
    t = read_config_file(config_path)["nightshift"]
    models = {k: Model(server=list(m["server"]), ready_url=m["ready_url"], base_url=m["base_url"],
                       model_name=m["model_name"], start_timeout_s=float(m.get("start_timeout_s", 600)))
              for k, m in t["models"].items()}
    s = Settings(root=_path(t["root"]), work_root=_path(t["work_root"]),
                 input_roots=[_path(p) for p in t.get("input_roots", [])],
                 approver=t["approver"], agent=list(t["agent"]), models=models)
    # A job's sandbox may write its work folder; it must never reach the queue and approve its own next job.
    if s.work_root.is_relative_to(s.root) or s.root.is_relative_to(s.work_root):
        raise ValueError("work_root and root must not contain each other")
    return s


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_status(folder: Path, **fields) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "status.json.tmp"
    tmp.write_text(json.dumps(fields, indent=2) + "\n")
    tmp.replace(folder / "status.json")


def status(job_id: str, state: str, summary: str, *, started: str | None = None, attempts: int = 0,
           model: str | None = None, blocker: str | None = None) -> dict:
    return {"id": job_id, "state": state, "started": started, "ended": now(), "attempts": attempts,
            "model": model, "summary": summary, "blocker": blocker}


def reject(s: Settings, path: Path, reason: str) -> None:
    """Move the file to failed/ and report it, without ever overwriting an earlier run's report."""
    stem = path.stem if jobs.ID_RE.fullmatch(path.stem) else "unnamed-job"
    out, n = s.root / "outbox" / stem, 1
    while out.exists():
        n += 1
        out = s.root / "outbox" / f"{stem}-rejected-{n}"
    write_status(out, **status(out.name, "rejected", f"Not run: {reason}.", blocker=reason))
    target = s.root / "failed" / f"{out.name}.md"
    path.replace(target)


def recover(s: Settings) -> None:
    """Anything still in running/ is from a run that died (we hold the lock, so nothing is running)."""
    for path in sorted((s.root / "running").glob("*.md")):
        out = s.root / "outbox" / path.stem
        write_status(out, **status(path.stem, "failed", "The runner stopped before the job finished.",
                                   blocker="runner_died"))
        path.replace(out / "job.md")


def prepare(s: Settings, job: jobs.Job) -> Path:
    workdir = _path(job.workdir)
    if workdir == s.work_root or not workdir.is_relative_to(s.work_root):
        raise jobs.Rejected("workdir is outside the work root")
    if workdir.exists() and (not workdir.is_dir() or any(workdir.iterdir())):
        raise jobs.Rejected("workdir is not empty")
    sources = [_path(p) for p in job.inputs]
    for src in sources:
        if not src.is_file() or not any(src.is_relative_to(r) for r in s.input_roots):
            raise jobs.Rejected("input is missing or outside the input roots")
    if len({p.name for p in sources}) != len(sources):
        raise jobs.Rejected("two inputs have the same name")
    (workdir / "inputs").mkdir(parents=True)
    for src in sources:
        shutil.copyfile(src, workdir / "inputs" / src.name)
    done = "".join(f"\n- {d}" for d in job.done_when)
    (workdir / "TASK.md").write_text(
        f"# {job.title}\n\n{job.prompt}\n\nInput files are in ./inputs/. Write these in this folder: "
        f"{', '.join(job.deliverables)}\n\nDone when:{done}\n")
    return workdir


def stop(p: subprocess.Popen) -> None:
    """Stop a process we started, and everything in its process group."""
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 10)):
        try:
            os.killpg(p.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            p.wait(wait)
        except subprocess.TimeoutExpired:
            continue
        if sig == signal.SIGKILL:
            return
        time.sleep(0.1)


def ready(url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as r:
            return r.status == 200
    except (OSError, ValueError):
        return False


def start_server(model: Model, log, deadline: float) -> subprocess.Popen:
    if ready(model.ready_url):
        raise RuntimeError("port_already_in_use")
    p = subprocess.Popen(model.server, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    limit = min(deadline, time.monotonic() + model.start_timeout_s)
    try:
        while time.monotonic() < limit:
            if p.poll() is not None:
                raise RuntimeError("server_exited")
            if ready(model.ready_url):
                return p
            time.sleep(0.2)
        raise RuntimeError("server_not_ready")
    except BaseException:
        stop(p)
        raise


def collect(job: jobs.Job, workdir: Path, out: Path) -> list[str]:
    """Copy deliverables out. Links are never followed: the agent could point one at a private file."""
    missing = []
    for name in job.deliverables:
        src = workdir / name.rstrip("/")
        if name.endswith("/"):
            if src.is_dir() and not src.is_symlink():
                shutil.copytree(src, out / src.name, symlinks=True, dirs_exist_ok=True,
                                ignore=lambda d, names: [n for n in names if os.path.islink(os.path.join(d, n))])
        elif src.is_file() and not src.is_symlink() and src.stat().st_size:
            shutil.copyfile(src, out / name)
        else:
            missing.append(name)
    return missing


def run_agent(s: Settings, model: Model, workdir: Path, log, deadline: float) -> int:
    values = {"workdir": str(workdir), "task_file": str(workdir / "TASK.md"),
              "base_url": model.base_url, "model_name": model.model_name}
    argv = [word.format(**values) for word in s.agent]
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    p = subprocess.Popen(argv, cwd=workdir, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    try:
        return p.wait(max(0.0, deadline - time.monotonic()))
    finally:
        stop(p)


def execute(s: Settings, job: jobs.Job, path: Path, minute: float) -> str:
    model = s.models[job.model]
    workdir = prepare(s, job)
    out = s.root / "outbox" / job.id
    running = s.root / "running" / f"{job.id}.md"
    path.replace(running)
    started, attempts = now(), 0
    # Written first, so a power cut still leaves a report.
    write_status(out, **status(job.id, "failed", "Started and never finished.", started=started,
                               model=job.model, blocker="unfinished"))
    deadline = time.monotonic() + job.max_runtime_min * minute
    state, blocker, missing = "failed", None, list(job.deliverables)
    try:
        with open(out / "log", "ab") as log:
            server = start_server(model, log, deadline)
            try:
                while attempts < job.max_attempts:
                    attempts += 1
                    code = run_agent(s, model, workdir, log, deadline)
                    missing = collect(job, workdir, out)
                    if code == 0 and not missing:
                        state, blocker = "done", None
                        break
                    blocker = f"agent_exit_{code}" if code else "missing_deliverables"
            finally:
                stop(server)
    except subprocess.TimeoutExpired:
        state, blocker = "timeout", "max_runtime"
        missing = collect(job, workdir, out)
    except BaseException as e:   # includes a kill signal: report first
        blocker = str(e) if isinstance(e, RuntimeError) else f"runner_error_{type(e).__name__}"
        if not isinstance(e, Exception):
            raise
    finally:
        wanted = [d for d in job.deliverables if not d.endswith("/")]
        if state == "failed" and len(missing) < len(wanted):
            state = "partial"
        summary = {"done": f"{job.title}: done.", "partial": f"{job.title}: partly done.",
                   "timeout": f"{job.title}: ran out of time.", "failed": f"{job.title}: failed."}[state]
        write_status(out, **status(job.id, state, summary, started=started, attempts=attempts,
                                   model=job.model, blocker=blocker))
        running.replace(out / "job.md")
    return state


def run_once(s: Settings, minute: float = 60.0) -> str | None:
    """Run the oldest runnable job. Returns its state, "busy", or None when there was nothing to run."""
    for name in FOLDERS:
        (s.root / name).mkdir(parents=True, exist_ok=True)
    with open(s.root / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
        recover(s)
        for path in sorted((s.root / "inbox").glob("*.md"), key=lambda p: (p.lstat().st_mtime, p.name)):
            try:
                job = jobs.load(path, s.approver)
                if path.stem != job.id:
                    raise jobs.Rejected("file name and id differ")
                if (s.root / "outbox" / job.id).exists():
                    raise jobs.Rejected("this id has already run")
                if job.model not in s.models:
                    raise jobs.Rejected("unknown model")
                return execute(s, job, path, minute)
            except jobs.Rejected as e:
                reject(s, path, str(e))
        return None
