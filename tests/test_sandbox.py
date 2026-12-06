"""The worker's sandbox, with fake docker, colima and vm_stat only (never the real tools, never the real claude)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from minions.errors import BadConfig, WorkerFailed
from orchestra import handoff as H
from orchestra import sandbox as S
from orchestra import sandbox_cli
from orchestra import worker as W
from sandbox_fakes import Fakes, vm_stat_text

FAKE = str(Path(__file__).resolve().parent / "fake_claude.py")
HARDENING = [["--rm"], ["--pull", "never"], ["--network", "none"], ["--read-only"], ["--tmpfs", S.TMPFS],
             ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges"], ["-w", "/work"]]
SHIM_ADDED = {"SHLVL", "PWD", "OLDPWD", "_", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}   # set by /bin/sh and Python itself


def g(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = (tmp_path / "repos").resolve()
    repo = root / "demo"
    repo.mkdir(parents=True)
    g(repo, "init", "-q", "-b", "main")
    g(repo, "config", "user.name", "T")
    g(repo, "config", "user.email", "t@example.invalid")
    (repo / "data.txt").write_text("start\n")
    (repo / "check.py").write_text("import sys\nsys.exit(0 if 'ok' in open('data.txt').read() else 1)\n")
    (repo / "uv.lock").write_text("version = 1\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-qm", "init")
    monkeypatch.setenv("FAKE_ARGV_OUT", str(tmp_path / "argv.json"))
    monkeypatch.setenv("FAKE_WRAPPER_OUT", str(tmp_path / "wrapper.json"))
    for k in ("FAKE_CLAUDE_MODE", "FAKE_TLDR", "FAKE_CONTENT", S.JOB_ENV):
        monkeypatch.delenv(k, raising=False)
    fakes = Fakes(tmp_path)
    raw = {"worker": {"claude_bin": FAKE, "repos_root": str(root), "scratch_dir": str(tmp_path / "scratch"),
                      "timeout_s": 20}, "sandbox": fakes.table}
    return W.parse_worker(raw), fakes, tmp_path, repo


def code(tp, repo, **kw):
    h = {"id": "job-1", "goal": "Make the check pass", "inputs": [], "done_when": ["check passes"], "authority": 2,
         "lane": "lane-a", "results_to": str(tp / "results" / "job-1.json"), "privacy_class": "low", "submitted_by": "s",
         "repo": str(repo), "branch": "lane-a/fix", "test_command": ["python3", "check.py"]}
    h.update(kw)
    return h


def out(tp):
    return json.loads((tp / "results" / "job-1.json").read_text())


def opt_pairs(argv):
    return [argv[i:i + 2] for i in range(len(argv) - 1)] + [[x] for x in argv]


# ---- config ----
def table(**kw):
    return {"colima_bin": "/srv/bin/colima", "docker_bin": "/srv/bin/docker", "state_dir": "/srv/sbx", **kw}


@pytest.mark.parametrize("bad", [{"extra": 1}, {"colima_profile": "default"}, {"colima_profile": "Bad Name"},
                                 {"busy_if_running": ["henchmen"]}, {"container_user": "0:0"},
                                 {"container_user": "root"}, {"state_dir": "rel"}, {"docker_bin": "docker"},
                                 {"container_memory_mb": 4096}, {"container_cpus": 3}, {"install": ["uv sync"]},
                                 {"lock_files": ["../x"]}, {"base_image": "Bad Image"}, {"cpus": True}])
def test_config_rejections(bad):
    with pytest.raises(BadConfig):
        S.parse_sandbox({"sandbox": table(**bad)})


def test_config_required_keys_and_defaults():
    assert S.parse_sandbox({}) is None
    with pytest.raises(BadConfig):
        S.parse_sandbox({"sandbox": {"docker_bin": "/srv/bin/docker", "state_dir": "/srv/s"}})
    with pytest.raises(BadConfig):
        S.parse_sandbox({"sandbox": {"colima_bin": "/srv/c", "docker_bin": "/srv/d"}})     # no state dir anywhere
    s = S.parse_sandbox({"sandbox": {"colima_bin": "/srv/c", "docker_bin": "/srv/d"}, "queue": {"state_dir": "/srv/q"}})
    assert s["state_dir"] == "/srv/q/sandbox" and s["colima_profile"] == "henchmen"
    assert s["docker_context"] == "colima-henchmen" and s["cpus"] == 2 and s["memory_gb"] == 2
    assert s["min_free_gb"] == 4 and s["gate_wait_s"] == 1800 and s["busy_if_running"] == []
    assert S.parse_sandbox({"sandbox": s}) == s                                          # re-parsing is idempotent


# ---- the container run ----
def test_run_args_hardening_env_and_single_mount():
    sb = S.parse_sandbox({"sandbox": table(container_user="1000:1000")})
    a = S.run_args(sb, "henchmen-sbx-job-1-abc", "/srv/repos/demo-wt-x", "henchmen-sbx-demo:0123456789ab",
                   ["python3", "check.py"])
    pairs = opt_pairs(a)
    for flag in HARDENING:
        assert flag in pairs, flag
    assert ["--user", "1000:1000"] in pairs and ["--memory", "1024m"] in pairs and ["--memory-swap", "1024m"] in pairs
    assert ["--cpus", "1"] in pairs and ["--pids-limit", "256"] in pairs and ["--name", "henchmen-sbx-job-1-abc"] in pairs
    envs = [a[i + 1] for i, x in enumerate(a) if x == "-e"]
    assert envs == [f"{k}={v}" for k, v in S.CONTAINER_ENV.items()]
    assert set(S.CONTAINER_ENV) == {"HOME", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8", "PATH", "VIRTUAL_ENV",
                                    "UV_PROJECT_ENVIRONMENT", "UV_OFFLINE", "UV_NO_SYNC", "UV_CACHE_DIR"}
    assert not any(x in ("-v", "--volume", "--env-file", "--privileged", "--cap-add", "--device", "-H", "--host")
                   for x in a)
    mounts = [a[i + 1] for i, x in enumerate(a) if x == "--mount"]
    assert mounts == ["type=bind,source=/srv/repos/demo-wt-x,target=/work"]
    assert a[-3:] == ["henchmen-sbx-demo:0123456789ab", "python3", "check.py"]
    print("DOCKER_RUN_ARGV", ["docker", "--context", sb["docker_context"], *a])


def test_run_args_refuse_unsafe_values():
    sb = S.parse_sandbox({"sandbox": table(container_user="1000:1000")})
    for name, wt, cmd in [("x", "/srv/a,source=/", ["t"]), ("x", "rel", ["t"]), ("x;y", "/srv/a", ["t"]),
                          ("x", "/srv/a", ["sh -c"]), ("x", "/srv/a", [])]:
        with pytest.raises(ValueError):
            S.run_args(sb, name, wt, "henchmen-sbx-demo:0123456789ab", cmd)


def test_tool_env_is_minimal(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-should-not-pass")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/srv/agent.sock")
    e = S.tool_env(S.parse_sandbox({"sandbox": table()}))
    assert set(e) == {"PATH", "HOME", "LANG"} and e["PATH"].startswith("/srv/bin:")


# ---- worker integration ----
def test_code_job_runs_tests_only_in_the_container(env, monkeypatch):
    cfg, fk, tp, repo = env
    tf = tp / "token"
    tf.write_text("tok-abc123\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "inherited-secret")
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "edit")
    assert W.run({**cfg, "token_file": str(tf)}, code(tp, repo)) == 0
    r = out(tp)
    assert r["status"] == "done" and r["tests"] == {"command": "python3 check.py", "passed": 1, "failed": 0}
    runs = fk.runs()
    assert len(runs) == 1                                  # the worker's own test run, in the container
    a = runs[0]["argv"]
    assert a[:2] == ["--context", "colima-henchmen"]
    wt = str(repo.parent / "demo-wt-lane-a-fix")
    assert [x for i, x in enumerate(a) if a[i - 1] == "--mount"] == [f"type=bind,source={wt},target=/work"]
    assert a[-2:] == ["python3", "check.py"] and a[-3].startswith("henchmen-sbx-demo:")
    for flag in HARDENING:
        assert flag in opt_pairs(a)
    for c in fk.docker()["calls"]:                        # no credential ever reaches docker (or the container)
        assert set(c["env"]) - SHIM_ADDED <= {"PATH", "HOME", "LANG"}
        assert "tok-abc123" not in json.dumps(c)
        assert "inherited-secret" not in json.dumps(c)
    assert not any(c["argv"][2:3] == ["build"] for c in fk.docker()["calls"])     # the worker never builds
    col = fk.colima()
    assert ["start", "--profile", "henchmen", "--cpu", "2", "--memory", "2", "--activate=false"] in col["calls"]
    assert col["calls"][-1] == ["stop", "--profile", "henchmen"] and not col["running"]["henchmen"]
    assert list(Path(cfg["sandbox"]["state_dir"], "leases").iterdir()) == []
    assert not Path(cfg["sandbox"]["state_dir"], "jobs", "job-1.json").exists()     # job context removed
    a = json.loads((tp / "argv.json").read_text())
    assert a["job"] == str(Path(cfg["sandbox"]["state_dir"], "jobs", "job-1.json"))
    assert a["path"].split(":")[0] == os.path.dirname(os.sys.executable)
    assert all(p.startswith("/") for p in a["path"].split(":"))


def test_wrapper_from_claude_ignores_arguments_and_gets_no_credential(env, monkeypatch):
    cfg, fk, tp, repo = env
    tf = tp / "token"
    tf.write_text("tok-abc123\n")
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sandboxtest")
    assert W.run({**cfg, "token_file": str(tf)}, code(tp, repo)) == 0
    w = json.loads((tp / "wrapper.json").read_text())
    assert w["rc"] == 0 and "[sandbox] exit code 0" in w["out"] and "running: python3 check.py" in w["out"]
    assert json.loads((tp / "argv.json").read_text())["token"] == "tok-abc123"     # claude has it ...
    runs = fk.runs()
    assert len(runs) == 2                                  # the model's run through the wrapper, then the worker's
    for c in runs:
        assert c["argv"][-2:] == ["python3", "check.py"]
        assert "evil" not in json.dumps(c["argv"]) and "curl" not in json.dumps(c["argv"])
        assert "tok-abc123" not in json.dumps(c)                                    # ... docker never
        assert set(c["env"]) - SHIM_ADDED <= {"PATH", "HOME", "LANG"}
    assert out(tp)["status"] == "done"


def test_wrapper_main_ignores_argv_and_cwd(env, monkeypatch, capsys):
    cfg, fk, tp, repo = env
    h = H.validate_handoff(code(tp, repo))
    wt, _ = W.prepare_worktree(cfg, h)
    fk.set_colima(running={"henchmen": True})
    ctx = S.write_context(cfg["sandbox"], h, wt, "henchmen-sbx-demo:0123456789ab", cfg["repos_root"], [])
    monkeypatch.setenv(S.JOB_ENV, ctx)
    monkeypatch.chdir(tp)                                  # not the work tree: cwd plays no part
    S.wrapper_main(["--image", "evil:1", "rm", "-rf", "/"])
    a = fk.runs()[0]["argv"]
    assert a[-3:] == ["henchmen-sbx-demo:0123456789ab", "python3", "check.py"] and "evil:1" not in a
    assert f"type=bind,source={wt},target=/work" in a


def test_wrapper_refuses_bad_context(env, monkeypatch, capsys):
    cfg, fk, tp, repo = env
    h = H.validate_handoff(code(tp, repo))
    wt, _ = W.prepare_worktree(cfg, h)
    fk.set_colima(running={"henchmen": True})
    assert S.wrapper_main() == 3                           # HENCHMEN_JOB unset
    ctx = S.write_context(cfg["sandbox"], h, wt, "henchmen-sbx-demo:0123456789ab", cfg["repos_root"], [])
    d = json.loads(Path(ctx).read_text())
    for bad in ({"worktree": str(repo)}, {"image": "evil:latest"}, {"deny_paths": [cfg["repos_root"]]}):
        Path(ctx).write_text(json.dumps({**d, **bad}))
        monkeypatch.setenv(S.JOB_ENV, ctx)
        assert S.wrapper_main() == 3
    moved = tp / "elsewhere.json"
    moved.write_text(json.dumps(d))
    monkeypatch.setenv(S.JOB_ENV, str(moved))
    assert S.wrapper_main() == 3
    assert fk.runs() == []
    assert "refused" in capsys.readouterr().out


def test_no_sandbox_table_blocks_authority_2(env):
    cfg, fk, tp, repo = env
    assert W.run({**cfg, "sandbox": None}, code(tp, repo)) == 0
    r = out(tp)
    assert r["status"] == "blocked" and "because no_sandbox;" in r["summary_tldr"]
    assert not (tp / "argv.json").exists() and fk.colima()["calls"] == []


def test_authority_0_needs_no_sandbox(env):
    cfg, fk, tp, repo = env
    h = {k: v for k, v in code(tp, repo, authority=0).items() if k not in ("branch", "test_command")}
    assert W.run({**cfg, "sandbox": None}, h) == 0 and out(tp)["status"] == "done"
    assert W.run(cfg, h) == 0 and fk.colima()["calls"] == []
    assert json.loads((tp / "argv.json").read_text())["job"] is None


def test_missing_image_blocks(env):
    cfg, fk, tp, repo = env
    fk.set_docker(images=["henchmen-sbx-demo:000000000000"])
    assert W.run(cfg, code(tp, repo)) == 0
    r = out(tp)
    assert r["status"] == "blocked" and "because no_sandbox_image;" in r["summary_tldr"]
    assert not (tp / "argv.json").exists() and not (repo.parent / "demo-wt-lane-a-fix").exists()
    assert fk.colima()["calls"][-1] == ["stop", "--profile", "henchmen"]           # lease released, VM stopped


def test_image_named_by_lockfile_of_committed_head(env):
    cfg, fk, tp, repo = env
    sb = cfg["sandbox"]
    t1 = S.image_for(sb, str(repo))
    assert S.OUR_IMAGE.match(t1) and t1.startswith("henchmen-sbx-demo:")
    (repo / "uv.lock").write_text("version = 2\n")        # uncommitted: no change
    assert S.image_for(sb, str(repo)) == t1
    g(repo, "commit", "-qam", "deps")
    assert S.image_for(sb, str(repo)) != t1


def test_build_uses_git_archive_of_committed_head(env):
    cfg, fk, tp, repo = env
    sb = cfg["sandbox"]
    (repo / "data.txt").write_text("model edit, not committed\n")
    (repo / "untracked.py").write_text("x = 1\n")
    tag = S.build_image(sb, str(repo))
    b = [c for c in fk.docker()["calls"] if c["argv"][2:3] == ["build"]]
    assert len(b) == 1
    a = b[0]["argv"]
    assert a[2:] == ["build", "--pull", "-t", tag, "-f", S.DOCKERFILE, "-"]
    tar = b[0]["tar"]
    assert tar["data.txt"] == "start\n" and "untracked.py" not in tar
    assert tar[S.DOCKERFILE].startswith("FROM ghcr.io/astral-sh/uv:") and "ENTRYPOINT []" in tar[S.DOCKERFILE]
    assert '["uv", "sync", "--frozen", "--no-install-project"]' in tar[S.DOCKERFILE]
    assert tag == S.image_for(sb, str(repo))


def test_tampered_gitfile_fails_without_host_git(env, monkeypatch):
    cfg, fk, tp, repo = env
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "tamper")
    assert W.run(cfg, code(tp, repo)) == 0
    r = out(tp)
    assert r["status"] == "failed" and "because worktree_tampered;" in r["summary_tldr"]
    assert g(repo, "rev-list", "--count", "lane-a/fix") == "1"


def test_container_error_and_timeout(env, monkeypatch):
    cfg, fk, tp, repo = env
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "edit")
    fk.set_docker(run_mode="error")
    W.run(cfg, code(tp, repo))
    assert "because sandbox_error;" in out(tp)["summary_tldr"]
    fk.set_docker(run_mode="hang")
    sb = {**cfg["sandbox"], "test_timeout_s": 1}
    W.run({**cfg, "sandbox": sb}, code(tp, repo, branch="lane-a/other"))
    r = out(tp)
    assert r["status"] == "failed" and "because tests_failed;" in r["summary_tldr"]
    kills = [c["argv"] for c in fk.docker()["calls"] if c["argv"][2:3] == ["kill"]]
    assert len(kills) == 1 and kills[0][3].startswith("henchmen-sbx-job-1-")
    assert kills[0][3] == next(x for x in fk.runs()[-1]["argv"] if x.startswith("henchmen-sbx-job-1-"))


# ---- memory gate ----
def test_parse_vm_stat():
    assert abs(S.parse_vm_stat(vm_stat_text(8)) - 8) < 0.01
    assert S.parse_vm_stat("garbage") is None


class Clock:
    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_gate_waits_then_sandbox_busy(env, monkeypatch):
    cfg, fk, tp, repo = env
    clk = Clock()
    monkeypatch.setattr(S, "_clock", clk.now)
    monkeypatch.setattr(S, "_sleep", clk.sleep)
    fk.set_free(5)                                         # 5 < 4 + 2 (VM not yet running)
    sb = {**cfg["sandbox"], "gate_wait_s": 100, "gate_poll_s": 30}
    assert W.run({**cfg, "sandbox": sb}, code(tp, repo)) == 0
    r = out(tp)
    assert r["status"] == "failed" and "because sandbox_busy;" in r["summary_tldr"]
    assert clk.sleeps == [30, 30, 30, 10] and fk.colima()["calls"] == [["status", "--profile", "henchmen"]] * 5
    assert not (tp / "argv.json").exists()


def test_gate_counts_vm_memory_only_when_starting(env):
    cfg, fk, tp, repo = env
    sb = cfg["sandbox"]
    fk.set_free(5)
    assert S.gate_reason(sb, vm_running=False) == "low_memory" and S.gate_reason(sb, vm_running=True) is None
    fk.vm_file.write_text("no vm_stat output")
    assert S.gate_reason(sb, vm_running=True) == "low_memory"                     # unknown memory: fail closed


def test_gate_busy_profile(env, monkeypatch):
    cfg, fk, tp, repo = env
    sb = S.parse_sandbox({"sandbox": {**fk.table, "busy_if_running": ["default"]}})
    fk.set_colima(running={"default": True})
    assert S.gate_reason(sb, False) == "busy_profile"
    with pytest.raises(WorkerFailed):
        S.wait_gate(sb)
    fk.set_colima(running={"default": False})
    assert S.gate_reason(sb, False) is None


def test_gate_passes_after_waiting(env, monkeypatch):
    cfg, fk, tp, repo = env
    clk = Clock()
    monkeypatch.setattr(S, "_clock", clk.now)

    def sleep(s):
        clk.sleep(s)
        fk.set_free(16)
    monkeypatch.setattr(S, "_sleep", sleep)
    fk.set_free(1)
    S.wait_gate({**cfg["sandbox"], "gate_wait_s": 100, "gate_poll_s": 30})
    assert clk.sleeps == [30]


# ---- lease and stop ----
def test_no_stop_when_not_started_by_us(env):
    cfg, fk, tp, repo = env
    fk.set_colima(running={"henchmen": True})
    with S.vm_lease(cfg["sandbox"], "job-1"):
        pass
    calls = fk.colima()["calls"]
    assert not any(c[0] in ("start", "stop") for c in calls) and fk.colima()["running"]["henchmen"]


def test_no_stop_while_another_lease_is_held(env):
    cfg, fk, tp, repo = env
    sb = cfg["sandbox"]
    with S.vm_lease(sb, "job-1"):
        other = Path(sb["state_dir"], "leases", "job-2-1.lease")
        other.write_text(str(os.getppid()))              # a live process holds it
        with S.vm_lease(sb, "job-3"):
            pass
    assert not any(c[0] == "stop" for c in fk.colima()["calls"]) and S.marker(sb).exists()
    other.unlink()
    with S.vm_lease(sb, "job-4"):
        pass
    assert fk.colima()["calls"][-1][0] == "stop" and not S.marker(sb).exists()


def test_stale_lease_is_dropped(env):
    cfg, fk, tp, repo = env
    sb = cfg["sandbox"]
    p = subprocess.Popen(["true"])
    p.wait()
    with S.vm_lease(sb, "job-1"):
        Path(sb["state_dir"], "leases", "dead-1.lease").write_text(str(p.pid))
    assert fk.colima()["calls"][-1][0] == "stop"


def test_start_failure_fails_job(env):
    cfg, fk, tp, repo = env
    fk.set_colima(fail_start=True)
    W.run(cfg, code(tp, repo))
    assert "because sandbox_start_failed;" in out(tp)["summary_tldr"]
    assert list(Path(cfg["sandbox"]["state_dir"], "leases").iterdir()) == []


# ---- selftest and CLI ----
def probe_line(**over):
    probes = {p: "blocked: X" for p in S.PROBES}
    probes.update(over)
    return "SELFTEST " + json.dumps({"probes": probes, "write_work": "ALLOWED"})


def test_judge_selftest():
    assert S.judge_selftest(probe_line())["ok"]
    assert not S.judge_selftest(probe_line(net_ip="ALLOWED"))["ok"]
    assert not S.judge_selftest(probe_line(clean_env="ALLOWED"))["ok"]
    assert not S.judge_selftest("nothing")["ok"]


def test_probe_script_has_the_four_required_probes(env):
    cfg, *_ = env
    s = S.probe_script(cfg["sandbox"])
    for p in ("net_ip", "write_root", "clean_env", "fork_capped"):
        assert f'probe("{p}"' in s
    compile(s, "probe", "exec")


def test_selftest_flow_with_fake_docker(env):
    cfg, fk, tp, repo = env
    fk.set_docker(run_mode="echo", stdout=probe_line())
    res = S.selftest(cfg["sandbox"])
    assert res["ok"] and "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ
    run = fk.runs()[0]
    assert S.CANARY not in json.dumps(run) and run["argv"][-2:] == ["python", "/work/probe.py"]
    for flag in HARDENING:
        assert flag in opt_pairs(run["argv"])
    assert [p.name for p in Path(cfg["sandbox"]["state_dir"]).glob("selftest-*")] == []
    fk.set_docker(stdout=probe_line(net_dns="ALLOWED"))
    assert not S.selftest(cfg["sandbox"])["ok"]


def test_cli_check_never_starts_the_vm(env, tmp_path, capsys):
    cfg, fk, tp, repo = env
    c = tp / "cfg.json"
    c.write_text(json.dumps({"sandbox": fk.table}))
    assert sandbox_cli.main(["--config", str(c), "check", str(repo)]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["running"] is False and res["repos"][str(repo)]["image"].startswith("henchmen-sbx-demo:")
    assert not any(x[0] == "start" for x in fk.colima()["calls"])
    assert sandbox_cli.main(["--config", str(c), "build", str(repo)]) == 0
    c.write_text(json.dumps({"worker": {}}))
    assert sandbox_cli.main(["--config", str(c), "check"]) == 1
