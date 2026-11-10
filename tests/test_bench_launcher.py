"""Bench launcher: preflight, memory guard, smoke, resume, watchdog. No model, no Docker, no launchd."""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import bench_launcher as bl  # noqa: E402


def args(tmp, **kw):
    a = bl.build_parser().parse_args(["--name", "t", "--model", "m", "--no-grade", "--poll-s", "0"] + [x for k, v in kw.items() for x in (f"--{k.replace('_', '-')}", str(v))])
    return a


@pytest.fixture
def results(tmp_path, monkeypatch):
    r = bl.REPO / "bench" / "results" / "test-launcher-tmp"
    r.mkdir(parents=True, exist_ok=True)
    yield r
    for f in r.iterdir():
        f.unlink()
    r.rmdir()


def row(task, **kw):
    return {"variant": "think_off", "task": task, "done": "stop", "content_len": 50, **kw}


def test_night_threshold():
    assert bl.required_free_pct(dt.datetime(2026, 11, 9, 23, 0)) == 15
    assert bl.required_free_pct(dt.datetime(2026, 11, 9, 6, 59)) == 15
    assert bl.required_free_pct(dt.datetime(2026, 11, 9, 7, 0)) == 50


def test_parse_free_pct():
    assert bl.parse_free_pct("System-wide memory free percentage: 63%\n") == 63
    assert bl.parse_free_pct("garbage") is None


def test_set_path_prepends_homebrew():
    env = {"PATH": "/usr/bin:/bin"}
    bl.set_path(env)
    assert env["PATH"].startswith("/opt/homebrew/bin:")


def test_criteria_required(results):
    with pytest.raises(bl.Fail) as e:
        bl.check_criteria(results)
    assert e.value.state == "no_criteria"
    (results / "criteria.md").write_text("PASS: 20/25\n")
    with pytest.raises(bl.Fail):
        bl.check_criteria(results)
    (results / "criteria.md").write_text("PASS: 20/25\n- FAIL: below 15\n")
    bl.check_criteria(results)


def test_results_dir_must_be_in_repo(tmp_path):
    with pytest.raises(bl.Fail):
        bl.check_results_dir(Path("/tmp/x"))
    bl.check_results_dir(bl.REPO / "bench" / "results" / "x")


def test_model_present(monkeypatch):
    monkeypatch.setattr(bl, "api", lambda u, p, timeout=0: {"models": [{"name": "a:latest"}, {"name": "hf.co/x/y:Q4"}]})
    assert bl.model_present("u", "a") and bl.model_present("u", "hf.co/x/y:Q4")
    assert not bl.model_present("u", "b")


def test_preflight_ollama_down(results, monkeypatch):
    (results / "criteria.md").write_text("PASS: a\nFAIL: b\n")
    monkeypatch.setattr(bl.shutil, "which", lambda c: "/bin/" + c)
    def boom(*a, **k):
        raise OSError("refused")
    monkeypatch.setattr(bl, "api", boom)
    with pytest.raises(bl.Fail) as e:
        bl.preflight(args(None), results, None)
    assert e.value.state == "ollama_down"


def test_preflight_path_missing(results, monkeypatch):
    monkeypatch.setattr(bl.shutil, "which", lambda c: None)
    with pytest.raises(bl.Fail) as e:
        bl.preflight(args(None), results, None)
    assert e.value.state == "path"


def test_memory_wait_times_out_with_status(results, monkeypatch):
    monkeypatch.setattr(bl, "loaded_models", lambda u: [])
    monkeypatch.setattr(bl, "free_pct", lambda: 5)
    monkeypatch.setattr(bl, "required_free_pct", lambda now=None: 50)
    t = iter(range(0, 100000, 1000))
    with pytest.raises(bl.Fail) as e:
        bl.wait_for_memory(args(None, memory_wait_min=1), results, clock=lambda: next(t), sleep=lambda s: None)
    assert e.value.code == bl.EXIT_MEMORY
    assert json.loads((results / "STATUS.json").read_text())["state"] == "waiting_memory"


def test_memory_blocked_by_loaded_model(monkeypatch):
    monkeypatch.setattr(bl, "loaded_models", lambda u: ["other"])
    ok, why = bl.memory_ok(args(None))
    assert not ok and "other" in why


def test_smoke_stops_on_length(results):
    jsonl = results / "t-think_off.jsonl"
    ran = []
    def fake(a, tid, res, jl, **k):
        ran.append(tid)
        return row(tid, done="length")
    with pytest.raises(bl.Fail) as e:
        bl.probe_stage(args(None), results, jsonl, ["slugify"], run=fake)
    assert e.value.code == bl.EXIT_SMOKE and ran == ["fix_chunked"]


def test_smoke_stops_on_empty():
    assert bl.bad_smoke_row(row("x", content_len=0)) == "empty content"
    assert bl.bad_smoke_row(row("x")) is None


def test_resume_skips_done_and_keeps_file(results):
    jsonl = results / "t-think_off.jsonl"
    old = "".join(json.dumps(row(t)) + "\n" for t in ["fix_chunked", "re_hex_color", "slugify"])
    jsonl.write_text(old)
    ran = []
    bl.probe_stage(args(None), results, jsonl, ["slugify", "toposort"], run=lambda a, t, r, j, **k: ran.append(t) or row(t))
    assert ran == ["toposort"]
    assert jsonl.read_text() == old


def test_run_task_appends_and_watchdog(results, monkeypatch):
    jsonl = results / "t-think_off.jsonl"
    jsonl.write_text('{"keep": 1}\n')

    class P:
        returncode = 0
        def __init__(self, polls): self.n = polls
        def poll(self):
            self.n -= 1
            return None if self.n > 0 else 0
        def kill(self): pass
        def wait(self): pass
    def fake_probe(a, tid, res):
        (res / ".current.out").write_text(json.dumps(row(tid)) + "\n")
        return P(2)
    monkeypatch.setattr(bl, "probe_one", fake_probe)
    bl.run_task(args(None), "slugify", results, jsonl, sleep=lambda s: None, busy_fn=lambda: True)
    assert jsonl.read_text().splitlines()[0] == '{"keep": 1}' and len(jsonl.read_text().splitlines()) == 2

    # stalled: idle model after stall_min
    t = iter(range(0, 100000, 1000))
    monkeypatch.setattr(bl, "probe_one", lambda a, tid, res: P(10**6))
    with pytest.raises(bl.Fail) as e:
        bl.run_task(args(None, stall_min=1), "x", results, jsonl, clock=lambda: next(t), sleep=lambda s: None, busy_fn=lambda: False)
    assert e.value.state == "stalled"
    # busy model: only the ceiling stops it
    t = iter(range(0, 100000, 1000))
    with pytest.raises(bl.Fail) as e:
        bl.run_task(args(None, stall_min=1, ceiling_min=10), "x", results, jsonl, clock=lambda: next(t), sleep=lambda s: None, busy_fn=lambda: True)
    assert "ceiling 10" in e.value.message


def test_done_marker_does_nothing_but_removes_label(results, monkeypatch):
    (results / "DONE").write_text("DONE\n")
    calls = []
    monkeypatch.setattr(bl.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    a = args(None, results_dir=results, label="se.test.x")
    assert bl.run(a) == 0
    assert calls == [["launchctl", "remove", "se.test.x"]]


def test_failure_removes_label_and_writes_status(results, monkeypatch):
    calls = []
    monkeypatch.setattr(bl.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    monkeypatch.setattr(bl.shutil, "which", lambda c: "/bin/" + c)
    a = args(None, results_dir=results, label="se.test.x")      # no criteria file
    assert bl.run(a) == bl.EXIT_PREFLIGHT
    assert calls[-1] == ["launchctl", "remove", "se.test.x"]
    assert json.loads((results / "STATUS.json").read_text())["state"] == "no_criteria"


def test_dry_run_touches_nothing(capsys):
    a = bl.build_parser().parse_args(["--name", "zz-dry", "--model", "m", "--ids", "slugify", "--dry-run", "--label", "x"])
    assert bl.run(a) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "launchctl remove x" in out
    assert not (bl.REPO / "bench/results" / f"{a.date}-zz-dry").exists()


def test_grade_unleases_on_failure(results, monkeypatch):
    jsonl = results / "t-think_off.jsonl"
    jsonl.write_text("")
    seen = []
    class R:
        returncode = 0
    vm = lambda action: seen.append(action) or R()
    def bad(*a, **k):
        raise bl.Fail(bl.EXIT_PREFLIGHT, "sandbox_down", "dead")
    monkeypatch.setattr(bl, "check_sandbox", bad)
    with pytest.raises(bl.Fail):
        bl.grade_stage(args(None), results, jsonl, vm)
    assert seen == ["up", "lease", "unlease", "down"]


def test_vm_cmd_runs_on_the_docker_host_over_ssh(tmp_path, monkeypatch):
    """With --docker-host, vm.sh must run on that host (not locally) and the lease pid is a remote one."""
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out = "4242\n" if "echo $!" in cmd[-1] else ""
        return bl.subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(bl.subprocess, "run", fake_run)
    vm = bl.make_vm_cmd(args(tmp_path, docker_host="mini"))
    vm("up"); vm("lease"); vm("unlease")
    assert all(c[0] == "ssh" and "mini" in c for c in calls)
    assert any("scripts/vm.sh up" in c[-1] for c in calls)
    assert any("scripts/vm.sh lease 4242" in c[-1] for c in calls)
    assert any("scripts/vm.sh unlease 4242" in c[-1] and "kill 4242" in c[-1] for c in calls)
