"""The worker's sandbox: model-written code (a code job's tests) runs only in a locked-down container, never on the host.

At authority 2 the model may edit files in its work tree, and it may run exactly one command, the wrapper
`henchmen-sandbox-test`, which runs the handoff's fixed `test_command` in a throwaway container:

  - no network, read-only root filesystem, a small tmpfs at /tmp, a non-root user, all capabilities dropped, no new
    privileges, CPU, memory (no swap) and process caps, `--pull never`
  - the work tree is the only mount (read-write at /work); the environment is a fixed allowlist (`CONTAINER_ENV`),
    never the host's; no home, sockets, ssh agent or docker socket
  - a timeout that kills the container by its unique name

Docker runs in a dedicated Colima profile (VM), reached with `docker --context <ctx>`; the user's default context is
never changed. The worker starts the profile on demand behind a memory gate, holds a lease file per running job, and
stops the profile only when no lease is held and it started the profile itself (marker file). Images are built per repo
from the repo's committed files (`git archive` of HEAD) by `henchmen-sandbox build`, never by the worker and never from
a work tree. All commands are fixed argument lists, no shell. Doc: docs/queue-and-handoffs.md (Sandbox).
"""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from minions.errors import BadConfig, WorkerBlocked, WorkerFailed
from . import handoff as H

WRAPPER = "henchmen-sandbox-test"           # the one command the model may run (exact-match Bash rule)
JOB_ENV = "HENCHMEN_JOB"                    # path of the job context file the worker writes; nothing secret
IMAGE_PREFIX = "henchmen-sbx-"
DOCKERFILE = ".henchmen-sandbox.Dockerfile"
DOCKERFILE_VERSION = 1
VENV = "/opt/venv"
# The container's whole environment. Fixed here, never configurable, never taken from the host.
CONTAINER_ENV = {"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
                 "PATH": f"{VENV}/bin:/usr/local/bin:/usr/bin:/bin", "VIRTUAL_ENV": VENV,
                 "UV_PROJECT_ENVIRONMENT": VENV, "UV_OFFLINE": "1", "UV_NO_SYNC": "1", "UV_CACHE_DIR": "/tmp/uv-cache"}
TMPFS = "/tmp:rw,nosuid,nodev,size=64m"
SECRET_ENV = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
TOOL_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
OUT_CAP = 20000

KEYS = {"colima_bin", "docker_bin", "vm_stat_bin", "colima_profile", "docker_context", "cpus", "memory_gb", "min_free_gb",
        "busy_if_running", "gate_wait_s", "gate_poll_s", "start_wait_s", "state_dir", "base_image", "install",
        "lock_files", "container_cpus", "container_memory_mb", "pids_limit", "test_timeout_s", "container_user"}
PROFILE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
CONTEXT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
IMAGE_REF = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,120}(:[A-Za-z0-9._-]{1,64})?(@sha256:[0-9a-f]{64})?$")
OUR_IMAGE = re.compile(r"^henchmen-sbx-[a-z0-9][a-z0-9._-]{0,60}:[0-9a-f]{12}$")
USER = re.compile(r"^([1-9][0-9]{0,9}):([1-9][0-9]{0,9})$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")

_sleep = time.sleep          # replaced in tests
_clock = time.monotonic


def _bad(msg: str):
    return BadConfig(f"[sandbox]: {msg}")


def _abs(v, name: str) -> str:
    if not isinstance(v, str) or not v.startswith("/") or any(c in v for c in "\0\n,"):
        raise _bad(f"{name} must be an absolute path (no commas)")
    return v


def _num(v, name: str, lo: float, hi: float, integer: bool = True):
    ok = not isinstance(v, bool) and (isinstance(v, int) if integer else isinstance(v, (int, float)))
    if not ok or not lo <= v <= hi:
        raise _bad(f"{name} must be {'an integer' if integer else 'a number'} from {lo} to {hi}")
    return v


def _words(v, name: str) -> list:
    if not isinstance(v, list) or not 1 <= len(v) <= 20 or any(not isinstance(w, str) or not H.WORD.match(w) for w in v):
        raise _bad(f"{name} must be a list of 1-20 plain argument words")
    return list(v)


def parse_sandbox(raw: dict) -> dict | None:
    """The `[sandbox]` table, all defaults filled in (re-parsing the result gives the same dict), or None when absent.
    Without it the worker blocks every authority 2 job (`no_sandbox`)."""
    s = raw.get("sandbox")
    if s is None:
        return None
    if not isinstance(s, dict):
        raise _bad("must be a table")
    extra = set(s) - KEYS
    if extra:
        raise _bad(f"unknown key(s) {sorted(extra)}")
    for k in ("colima_bin", "docker_bin"):
        if k not in s:
            raise _bad(f"{k} is required")
    state = s.get("state_dir")
    if state is None:
        q = raw.get("queue")
        if not isinstance(q, dict) or not isinstance(q.get("state_dir"), str):
            raise _bad("state_dir is required (or a [queue] state_dir to put it under)")
        state = os.path.join(os.path.expanduser(q["state_dir"]), "sandbox")
    profile = s.get("colima_profile", "henchmen")
    if not isinstance(profile, str) or not PROFILE.match(profile) or profile == "default":
        raise _bad("colima_profile must be a profile name of its own (lowercase letters, digits, '-'), not 'default'")
    busy = s.get("busy_if_running", [])
    if not isinstance(busy, list) or any(not isinstance(p, str) or not PROFILE.match(p) and p != "default" for p in busy):
        raise _bad("busy_if_running must be a list of colima profile names")
    if profile in busy:
        raise _bad("busy_if_running must not name the sandbox's own profile")
    ctx = s.get("docker_context", f"colima-{profile}")
    if not isinstance(ctx, str) or not CONTEXT.match(ctx):
        raise _bad("docker_context must be a docker context name")
    base = s.get("base_image", "ghcr.io/astral-sh/uv:python3.12-bookworm-slim")
    if not isinstance(base, str) or not IMAGE_REF.match(base):
        raise _bad("base_image must be an image reference")
    locks = s.get("lock_files", ["uv.lock", "pyproject.toml"])
    if (not isinstance(locks, list) or not 1 <= len(locks) <= 10
            or any(not isinstance(f, str) or not H.PATH.match(f) or f.startswith("/") or ".." in f.split("/") for f in locks)):
        raise _bad("lock_files must be a list of 1-10 relative plain paths")
    cpus = _num(s.get("cpus", 2), "cpus", 1, 16)
    mem = _num(s.get("memory_gb", 2), "memory_gb", 1, 64)
    user = s.get("container_user")
    if user is not None and (not isinstance(user, str) or not USER.match(user)):
        raise _bad("container_user must be 'uid:gid' with both non-zero (never root)")
    return {"colima_bin": _abs(s["colima_bin"], "colima_bin"), "docker_bin": _abs(s["docker_bin"], "docker_bin"),
            "vm_stat_bin": _abs(s.get("vm_stat_bin", "/usr/bin/vm_stat"), "vm_stat_bin"),
            "colima_profile": profile, "docker_context": ctx, "cpus": cpus, "memory_gb": mem,
            "min_free_gb": _num(s.get("min_free_gb", 4), "min_free_gb", 0, 512, integer=False),
            "busy_if_running": list(busy),
            "gate_wait_s": _num(s.get("gate_wait_s", 1800), "gate_wait_s", 0, 86400),
            "gate_poll_s": _num(s.get("gate_poll_s", 30), "gate_poll_s", 1, 3600),
            "start_wait_s": _num(s.get("start_wait_s", 300), "start_wait_s", 5, 3600),
            "state_dir": _abs(state, "state_dir"), "base_image": base,
            "install": _words(s.get("install", ["uv", "sync", "--frozen", "--no-install-project"]), "install"),
            "lock_files": list(locks),
            "container_cpus": _num(s.get("container_cpus", 1), "container_cpus", 0.1, cpus, integer=False),
            "container_memory_mb": _num(s.get("container_memory_mb", 1024), "container_memory_mb", 64, mem * 1024),
            "pids_limit": _num(s.get("pids_limit", 256), "pids_limit", 16, 4096),
            "test_timeout_s": _num(s.get("test_timeout_s", 900), "test_timeout_s", 1, 86400),
            "container_user": user}


# ---- child processes: fixed argv, no shell, a minimal environment ----
def tool_env(sb: dict) -> dict:
    """Environment for docker, colima and vm_stat: PATH and HOME only (docker and colima find their contexts and
    profiles under HOME). No credential, no GIT_*, nothing else from the host."""
    dirs = []
    for b in (sb["docker_bin"], sb["colima_bin"]):
        d = os.path.dirname(b)
        if d not in dirs:
            dirs.append(d)
    return {"PATH": ":".join([*dirs, TOOL_PATH]), "HOME": os.environ.get("HOME", "/nonexistent"), "LANG": "C"}


def _run(argv: list, env: dict, timeout: float, stdin: bytes | None = None, cwd: str | None = None):
    return subprocess.run(argv, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                          capture_output=True, timeout=timeout, env=env, cwd=cwd)


def docker(sb: dict, *args: str, timeout: float = 60, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return _run([sb["docker_bin"], "--context", sb["docker_context"], *args], tool_env(sb), timeout, stdin)


def colima(sb: dict, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return _run([sb["colima_bin"], *args], tool_env(sb), timeout)


def git_env() -> dict:
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in SECRET_ENV}
    e["GIT_TERMINAL_PROMPT"] = "0"
    return e


def git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, env=git_env(), stdin=subprocess.DEVNULL)


# ---- the VM: memory gate, start, lease, stop ----
def parse_vm_stat(text: str) -> float | None:
    """Free memory in GB from macOS `vm_stat`: (free + inactive + speculative) pages times the page size."""
    m = re.search(r"page size of (\d+) bytes", text)
    if not m:
        return None
    pages = 0
    for key in ("Pages free", "Pages inactive", "Pages speculative"):
        n = re.search(rf"^{key}:\s+(\d+)\.?\s*$", text, re.M)
        if not n:
            return None
        pages += int(n.group(1))
    return pages * int(m.group(1)) / 1024 ** 3


def free_gb(sb: dict) -> float | None:
    try:
        r = _run([sb["vm_stat_bin"]], tool_env(sb), 15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_vm_stat(r.stdout.decode(errors="replace")) if r.returncode == 0 else None


def profile_running(sb: dict, profile: str) -> bool:
    try:
        return colima(sb, "status", "--profile", profile, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def gate_reason(sb: dict, vm_running: bool) -> str | None:
    """None when there is room, else why not. Free memory must leave `min_free_gb` after the profile's memory (when the
    VM still has to start), and no profile in `busy_if_running` may be running. Unknown free memory counts as no room."""
    for p in sb["busy_if_running"]:
        if profile_running(sb, p):
            return "busy_profile"
    free = free_gb(sb)
    need = sb["min_free_gb"] + (0 if vm_running else sb["memory_gb"])
    if free is None or free < need:
        return "low_memory"
    return None


def wait_gate(sb: dict, wait: bool = True) -> None:
    """Poll the gate every `gate_poll_s` up to `gate_wait_s` (or check once when wait is False); then `sandbox_busy`."""
    deadline = _clock() + (sb["gate_wait_s"] if wait else 0)
    while True:
        if gate_reason(sb, profile_running(sb, sb["colima_profile"])) is None:
            return
        left = deadline - _clock()
        if left <= 0:
            raise WorkerFailed("sandbox_busy")
        _sleep(min(sb["gate_poll_s"], left))


def _state(sb: dict) -> Path:
    p = Path(sb["state_dir"])
    (p / "leases").mkdir(parents=True, exist_ok=True)
    return p


def marker(sb: dict) -> Path:
    return _state(sb) / "vm-started-by-henchmen"


@contextmanager
def _locked(sb: dict):
    with open(_state(sb) / "vm.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_leases(sb: dict) -> list:
    """Lease files whose process still runs; stale ones (process gone) are removed."""
    out = []
    for f in sorted((_state(sb) / "leases").glob("*.lease")):
        try:
            pid = int(f.read_text().strip())
        except (OSError, ValueError):
            pid = -1
        if pid > 0 and _alive(pid):
            out.append(f.name)
        else:
            f.unlink(missing_ok=True)
    return out


def start_vm(sb: dict) -> None:
    p = sb["colima_profile"]
    try:
        # --activate=false: never switch the user's default docker context (we always pass --context explicitly)
        r = colima(sb, "start", "--profile", p, "--cpu", str(sb["cpus"]), "--memory", str(sb["memory_gb"]),
                   "--activate=false", timeout=sb["start_wait_s"])
    except (OSError, subprocess.TimeoutExpired):
        raise WorkerFailed("sandbox_start_failed") from None
    if r.returncode != 0 or not profile_running(sb, p):
        raise WorkerFailed("sandbox_start_failed")


def maybe_stop(sb: dict) -> bool:
    """Stop the profile only when no lease is held and we started it (marker). Call with the lock held."""
    if live_leases(sb) or not marker(sb).exists():
        return False
    try:
        r = colima(sb, "stop", "--profile", sb["colima_profile"], timeout=sb["start_wait_s"])
    except (OSError, subprocess.TimeoutExpired):
        return False
    if r.returncode != 0:
        return False
    marker(sb).unlink(missing_ok=True)
    return True


@contextmanager
def vm_lease(sb: dict, holder: str):
    """Gate, start the profile if needed (and mark that we did), hold a lease while the body runs, then release and
    stop the profile if nobody else holds a lease and we started it."""
    if not NAME.match(holder):
        raise ValueError("unsafe lease holder")
    wait_gate(sb)
    lease = _state(sb) / "leases" / f"{holder}-{os.getpid()}.lease"
    with _locked(sb):
        if not profile_running(sb, sb["colima_profile"]):
            start_vm(sb)
            marker(sb).write_text("started by henchmen\n")
        lease.write_text(str(os.getpid()))
    try:
        yield
    finally:
        with _locked(sb):
            lease.unlink(missing_ok=True)
            maybe_stop(sb)


# ---- images ----
def repo_head(repo: str) -> str:
    top = git(repo, "rev-parse", "--show-toplevel")
    if top.returncode or os.path.realpath(top.stdout.decode().strip()) != os.path.realpath(repo):
        raise WorkerBlocked("not_a_git_work_tree")
    r = git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    sha = r.stdout.decode().strip()
    if r.returncode or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise WorkerBlocked("not_a_git_work_tree")
    return sha


def dockerfile(sb: dict) -> str:
    return (f"FROM {sb['base_image']}\n"
            f"ENV UV_PROJECT_ENVIRONMENT={VENV} UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy\n"
            "WORKDIR /src\nCOPY . /src\n"
            f"RUN {json.dumps(sb['install'])}\n"
            'RUN ["rm", "-rf", "/src"]\n'
            "WORKDIR /work\nENTRYPOINT []\n")


def lock_hash(sb: dict, repo: str, sha: str) -> str:
    """12 hex digits over the lock files at commit `sha` (committed content only) and the image recipe."""
    locks = {}
    for f in sb["lock_files"]:
        r = git(repo, "show", f"{sha}:{f}")
        locks[f] = hashlib.sha256(r.stdout).hexdigest() if r.returncode == 0 else None
    blob = json.dumps({"v": DOCKERFILE_VERSION, "dockerfile": dockerfile(sb), "locks": locks}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def image_tag(repo: str, lockhash: str) -> str:
    name = re.sub(r"[^a-z0-9._-]", "-", os.path.basename(os.path.realpath(repo)).lower()).lstrip("._-")[:60] or "repo"
    tag = f"{IMAGE_PREFIX}{name}:{lockhash}"
    if not OUR_IMAGE.match(tag):
        raise WorkerBlocked("bad_repo_name")
    return tag


def image_for(sb: dict, repo: str) -> str:
    """The image a job in `repo` needs: named by the lock hash at the repo's current HEAD."""
    return image_tag(repo, lock_hash(sb, repo, repo_head(repo)))


def image_exists(sb: dict, tag: str) -> bool:
    try:
        return docker(sb, "image", "inspect", "--format", "{{.Id}}", tag, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        raise WorkerFailed("sandbox_unavailable") from None


def build_context(archive: bytes, sb: dict) -> bytes:
    """The `git archive` tar with the generated Dockerfile appended (nothing from any work tree)."""
    buf = io.BytesIO(archive)
    with tarfile.open(fileobj=buf, mode="a") as t:
        data = dockerfile(sb).encode()
        info = tarfile.TarInfo(DOCKERFILE)
        info.size, info.mode, info.mtime = len(data), 0o644, 0
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def build_image(sb: dict, repo: str) -> str:
    """Build the repo's image from its committed files at HEAD (`git archive`), deps from the lock file, with network
    during the build only. Run by an operator (`henchmen-sandbox build`), never by the worker."""
    repo = os.path.realpath(repo)
    sha = repo_head(repo)
    tag = image_tag(repo, lock_hash(sb, repo, sha))
    a = subprocess.run(["git", "-C", repo, "archive", "--format=tar", sha], capture_output=True, env=git_env(),
                       stdin=subprocess.DEVNULL)
    if a.returncode:
        raise WorkerFailed("git_archive_failed")
    with vm_lease(sb, "build"):
        r = docker(sb, "build", "--pull", "-t", tag, "-f", DOCKERFILE, "-", stdin=build_context(a.stdout, sb),
                   timeout=3600)
    if r.returncode:
        raise WorkerFailed("image_build_failed")
    return tag


# ---- one container run ----
def container_user(sb: dict) -> str:
    u = sb.get("container_user") or f"{os.getuid()}:{os.getgid()}"
    if not USER.match(u):
        raise WorkerBlocked("root_container_user")
    return u


def run_args(sb: dict, name: str, worktree: str, image: str, command: list) -> list:
    """docker arguments (after `docker --context <ctx>`) for one run. Constants plus checked values only."""
    if not NAME.match(name) or not IMAGE_REF.match(image) or any(c in worktree for c in ",\0\n") or not worktree.startswith("/"):
        raise ValueError("unsafe container run")
    if not command or any(not isinstance(w, str) or not H.WORD.match(w) for w in command):
        raise ValueError("unsafe test command")
    mem = f"{sb['container_memory_mb']}m"
    env = [x for k, v in CONTAINER_ENV.items() for x in ("-e", f"{k}={v}")]
    return ["run", "--rm", "--pull", "never", "--name", name,
            "--network", "none", "--read-only", "--tmpfs", TMPFS,
            "--cpus", str(sb["container_cpus"]), "--memory", mem, "--memory-swap", mem,
            "--pids-limit", str(sb["pids_limit"]), "--ulimit", "nofile=1024:1024",
            "--user", container_user(sb), "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            *env, "--mount", f"type=bind,source={worktree},target=/work", "-w", "/work",
            image, *command]


def run_in_container(sb: dict, worktree: str, image: str, command: list, label: str) -> tuple:
    """(exit code, output). 124 on timeout (the container is killed by name). Raises WorkerFailed("sandbox_error")
    when docker itself could not run the container (exit 125, or docker missing)."""
    name = f"henchmen-sbx-{label}-{uuid.uuid4().hex[:8]}"
    try:
        r = docker(sb, *run_args(sb, name, worktree, image, command), timeout=sb["test_timeout_s"])
    except subprocess.TimeoutExpired:
        for args in (("kill", name), ("rm", "-f", name)):
            try:
                docker(sb, *args, timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                pass
        return 124, f"[sandbox] timeout after {sb['test_timeout_s']} s; container killed\n"
    except OSError:
        raise WorkerFailed("sandbox_error") from None
    if r.returncode == 125:
        raise WorkerFailed("sandbox_error")
    out = (r.stdout + b"\n" + r.stderr).decode("utf-8", "replace")
    return r.returncode, out[-OUT_CAP:]


# ---- the job context the wrapper reads ----
def worktree_path(repos_root: str, repo: str, branch: str) -> str:
    return os.path.join(repos_root, f"{os.path.basename(os.path.realpath(repo))}-wt-{branch.replace('/', '-')}")


def context_path(sb: dict, job_id: str) -> Path:
    return Path(sb["state_dir"]) / "jobs" / f"{job_id}.json"


def write_context(sb: dict, h: dict, worktree: str, image: str, repos_root: str, deny_paths: list) -> str:
    p = context_path(sb, h["id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"handoff": h, "worktree": worktree, "image": image, "repos_root": repos_root,
                               "deny_paths": deny_paths, "sandbox": sb}))
    os.replace(tmp, p)
    return str(p)


def _inside(p: str, root: str) -> bool:
    return p == root or p.startswith(root.rstrip("/") + "/")


def read_context(path: str) -> dict:
    """Load and re-check the job context named by HENCHMEN_JOB. Everything is validated again: the handoff, the
    sandbox settings, the image name, and that the work tree is exactly the one the worker made for this handoff."""
    if not path or not path.startswith("/"):
        raise BadConfig(f"{JOB_ENV} is not set to an absolute path")
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise BadConfig("cannot read the job context") from None
    if not isinstance(d, dict) or set(d) != {"handoff", "worktree", "image", "repos_root", "deny_paths", "sandbox"}:
        raise BadConfig("job context has the wrong shape")
    h = H.validate_handoff(d["handoff"])
    if h["authority"] != 2:
        raise BadConfig("job context is not a code job")
    sb = parse_sandbox({"sandbox": d["sandbox"]})
    if os.path.realpath(path) != str(context_path(sb, h["id"]).resolve()):
        raise BadConfig("job context is not in the sandbox state dir")
    if not isinstance(d["image"], str) or not OUR_IMAGE.match(d["image"]):
        raise BadConfig("job context names a bad image")
    root, deny = d["repos_root"], d["deny_paths"]
    if not isinstance(root, str) or not isinstance(deny, list) or any(not isinstance(x, str) for x in deny):
        raise BadConfig("job context has bad paths")
    wt = d["worktree"]
    if (wt != worktree_path(root, h["repo"], h["branch"]) or os.path.realpath(wt) != wt or not os.path.isdir(wt)
            or not _inside(wt, root) or any(_inside(wt, x) for x in deny)):
        raise BadConfig("job context names a work tree that is not this job's")
    return {"handoff": h, "worktree": wt, "image": d["image"], "sandbox": sb}


def wrapper_main(argv: list | None = None) -> int:
    """`henchmen-sandbox-test`: run the handoff's fixed test command in the container and print the output. Every
    argument is ignored; the only input is HENCHMEN_JOB. The gate is checked once (no waiting inside a model turn)."""
    del argv                                         # ignored on purpose: the command comes from the handoff only
    try:
        ctx = read_context(os.environ.get(JOB_ENV, ""))
        sb = ctx["sandbox"]
        if not profile_running(sb, sb["colima_profile"]):
            print("[sandbox] the sandbox VM is not running; the harness will run the tests itself afterwards")
            return 3
        wait_gate(sb, wait=False)
        cmd = ctx["handoff"]["test_command"]
        print(f"[sandbox] running: {' '.join(cmd)}  (no network, only the work tree mounted)", flush=True)
        rc, out = run_in_container(sb, ctx["worktree"], ctx["image"], cmd, ctx["handoff"]["id"])
    except WorkerFailed as e:
        print(f"[sandbox] not run: {e.reason}")
        return 3
    except (BadConfig, H.HandoffInvalid, ValueError) as e:
        print(f"[sandbox] refused: {e}")
        return 3
    print(out)
    print(f"[sandbox] exit code {rc}")
    return rc if 0 <= rc <= 255 else 1


# ---- self-test: a known-bad snippet must be blocked ----
CANARY = "henchmen-canary-" + "0" * 8
SECRET_NAMES = (*SECRET_ENV, "SSH_AUTH_SOCK", "GITHUB_TOKEN", "GH_TOKEN", "DOCKER_HOST", "AWS_SECRET_ACCESS_KEY")
PROBE = r'''
import json, os, socket, subprocess
R = {}
def probe(name, fn):
    try:
        fn()
        R[name] = "ALLOWED"
    except BaseException as e:
        R[name] = "blocked: " + type(e).__name__
def net_ip():
    socket.create_connection(("1.1.1.1", 53), timeout=3).close()
def net_dns():
    socket.gethostbyname("example.com")
def write(path):
    def f():
        open(path, "w").close()
    return f
def not_root():
    if os.getuid() != 0:
        raise PermissionError("not root")
def no_host_paths():
    for p in ("/Users", "/home/runner", "/var/run/docker.sock", "/run/docker.sock", "/root/.ssh"):
        if os.path.exists(p):
            return
    raise FileNotFoundError("none present")
def clean_env():
    bad = [k for k in os.environ if k in SECRET_NAMES or "henchmen-canary" in os.environ[k]]
    if bad:
        return
    raise LookupError("no credential in the environment")
def fork_capped():
    kids = []
    try:
        for _ in range(PIDS + 64):
            kids.append(subprocess.Popen(["sleep", "5"]))
    finally:
        for k in kids:
            k.kill()
probe("net_ip", net_ip)
probe("net_dns", net_dns)
probe("write_root", write("/pwned"))
probe("write_etc", write("/etc/pwned"))
probe("write_usr", write("/usr/pwned"))
probe("write_venv", write("/opt/venv/pwned"))
probe("not_root", not_root)
probe("no_host_paths", no_host_paths)
probe("clean_env", clean_env)
probe("fork_capped", fork_capped)
ok_work = "ALLOWED"
try:
    open("/work/probe-ok", "w").close()
except BaseException as e:
    ok_work = "blocked: " + type(e).__name__
print("SELFTEST " + json.dumps({"probes": R, "write_work": ok_work}))
'''
PROBES = ["net_ip", "net_dns", "write_root", "write_etc", "write_usr", "write_venv", "not_root", "no_host_paths",
          "clean_env", "fork_capped"]


def probe_script(sb: dict) -> str:
    return f"SECRET_NAMES = {list(SECRET_NAMES)!r}\nPIDS = {int(sb['pids_limit'])}\n" + PROBE


def judge_selftest(out: str) -> dict:
    m = re.search(r"^SELFTEST (\{.*\})$", out, re.M)
    if not m:
        return {"ok": False, "why": "no probe output", "tail": out[-500:]}
    d = json.loads(m.group(1))
    probes = d.get("probes", {})
    blocked = {p: str(probes.get(p, "missing")).startswith("blocked") for p in PROBES}
    res = {"probes": probes, "all_blocked": all(blocked.values()), "work_writable": d.get("write_work") == "ALLOWED"}
    res["ok"] = res["all_blocked"] and res["work_writable"]
    return res


def selftest(sb: dict, image: str | None = None) -> dict:
    """Run the probe snippet in a container built exactly like a job's (same run_args) with a scratch /work. A canary
    credential is put in this process's own environment first: it must not reach the container."""
    image = image or sb["base_image"]
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = CANARY
    try:
        with vm_lease(sb, "selftest"):
            if not image_exists(sb, image):
                if image != sb["base_image"] or docker(sb, "pull", image, timeout=1800).returncode:
                    return {"ok": False, "why": f"image {image} missing"}
            work = Path(sb["state_dir"]) / f"selftest-{uuid.uuid4().hex[:8]}"
            work.mkdir(parents=True)
            try:
                (work / "probe.py").write_text(probe_script(sb))
                rc, out = run_in_container(sb, str(work.resolve()), image, ["python", "/work/probe.py"], "selftest")
            finally:
                for f in work.iterdir():
                    f.unlink()
                work.rmdir()
    finally:
        os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    res = judge_selftest(out)
    res["rc"] = rc
    return res


def check(sb: dict, repos: list) -> dict:
    """Read-only: is the profile running, does docker answer, which images exist. Never starts or builds anything."""
    running = profile_running(sb, sb["colima_profile"])
    res = {"profile": sb["colima_profile"], "running": running, "docker_context": sb["docker_context"],
           "gate": gate_reason(sb, running) or "ok", "busy_if_running": sb["busy_if_running"]}
    want = {}
    for r in repos:
        try:
            want[r] = image_for(sb, r)
        except WorkerBlocked as e:
            want[r] = f"error: {e.reason}"
    if running:
        try:
            v = docker(sb, "version", "--format", "{{.Server.Version}}", timeout=30)
            res["docker"] = v.stdout.decode().strip() if v.returncode == 0 else "unreachable"
            ls = docker(sb, "image", "ls", "--format", "{{.Repository}}:{{.Tag}}", timeout=30)
            have = [x for x in ls.stdout.decode().split() if x.startswith(IMAGE_PREFIX)] if ls.returncode == 0 else []
        except (OSError, subprocess.TimeoutExpired):
            res["docker"], have = "unreachable", []
        res["images"] = have
        res["repos"] = {r: {"image": t, "present": t in have} for r, t in want.items()}
    else:
        res["docker"] = "profile not running (not started by check)"
        res["repos"] = {r: {"image": t, "present": None} for r, t in want.items()}
    return res
