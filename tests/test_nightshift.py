"""Night shift against a fake model server and a fake agent; no real model is used."""
from __future__ import annotations

import json
import socket
import sys
import urllib.request

import pytest

from nightshift import runner

AGENT = """
import os, sys, time
mode = open('TASK.md').read()
if 'ENDLESS' in mode: time.sleep(60)
if 'CRASH' in mode: sys.exit(3)
if 'LINK' in mode: os.symlink(sys.argv[1], 'result.md'); sys.exit(0)
if 'HALF' in mode: open('result.md', 'w').write('x'); sys.exit(1)
open('result.md', 'w').write('# ok\\n')
"""


@pytest.fixture
def env(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (tmp_path / "agent.py").write_text(AGENT)
    (tmp_path / "inputs").mkdir()
    (tmp_path / "secret").write_text("secret")
    url = f"http://127.0.0.1:{port}/"
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"nightshift": {
        "root": str(tmp_path / "q"), "work_root": str(tmp_path / "work"), "input_roots": [str(tmp_path / "inputs")],
        "approver": "owner", "agent": [sys.executable, str(tmp_path / "agent.py"), str(tmp_path / "secret")],
        "models": {"fake": {"server": [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
                                       "--directory", str(tmp_path / "inputs")],
                            "ready_url": url, "base_url": url, "model_name": "fake", "start_timeout_s": 20}}}}))
    (tmp_path / "q" / "inbox").mkdir(parents=True)
    return tmp_path, runner.settings(str(cfg)), url


def submit(tmp, job_id="j1", task="write it", drop=(), **over):
    h = {"id": job_id, "title": "T", "approved_by": "owner", "approved_at": "2030-01-01T22:00+01:00",
         "model": "fake", "max_runtime_min": "5", "workdir": str(tmp / "work" / job_id), **over}
    head = "".join(f"{k}: {v}\n" for k, v in h.items() if k not in drop)
    if "deliverables" not in drop:
        head += "deliverables:\n  - result.md   # summary\n  - raw/\n"
    (tmp / "q" / "inbox" / f"{job_id}.md").write_text(f"---\n{head}---\n{task}\n")


def report(tmp, job_id="j1"):
    return json.loads((tmp / "q" / "outbox" / job_id / "status.json").read_text())


def server_down(url):
    try:
        urllib.request.urlopen(url, timeout=2)
    except OSError:
        return True
    return False


def test_done(env):
    tmp, s, url = env
    submit(tmp)
    assert runner.run_once(s) == "done"
    assert report(tmp)["state"] == "done" and report(tmp)["attempts"] == 1
    assert (tmp / "q/outbox/j1/result.md").read_text() == "# ok\n"
    assert not list((tmp / "q/running").iterdir())
    assert server_down(url)


def test_timeout_stops_server(env):
    tmp, s, url = env
    submit(tmp, task="ENDLESS", max_runtime_min="3")
    assert runner.run_once(s, minute=1.0) == "timeout"
    assert report(tmp)["blocker"] == "max_runtime"
    assert server_down(url)


@pytest.mark.parametrize("kwargs, reason", [
    ({"drop": ("approved_by",)}, "not approved"),
    ({"approved_by": "agent"}, "not approved"),
    ({"network": "true"}, "network"),
    ({"model": "other"}, "unknown model"),
    ({"workdir": "/"}, "outside the work root"),
    ({"surprise": "1"}, "unknown key"),
])
def test_rejected_runs_nothing(env, kwargs, reason):
    tmp, s, _ = env
    submit(tmp, **kwargs)
    assert runner.run_once(s) is None
    assert report(tmp)["state"] == "rejected" and reason in report(tmp)["blocker"]
    assert (tmp / "q/failed/j1.md").exists() and not (tmp / "work").exists()


def test_input_outside_roots_rejected(env):
    tmp, s, _ = env
    submit(tmp, task="x")
    p = tmp / "q/inbox/j1.md"
    p.write_text(p.read_text().replace("deliverables:", f"inputs:\n  - {tmp}/secret\ndeliverables:"))
    assert runner.run_once(s) is None
    assert "input" in report(tmp)["blocker"]


def test_crash_retries_then_fails(env):
    tmp, s, _ = env
    submit(tmp, task="CRASH", max_attempts="2")
    assert runner.run_once(s) == "failed"
    assert report(tmp)["attempts"] == 2 and report(tmp)["blocker"] == "agent_exit_3"


def test_partial(env):
    tmp, s, _ = env
    submit(tmp, task="HALF")
    p = tmp / "q/inbox/j1.md"
    p.write_text(p.read_text().replace("  - raw/\n", "  - other.md\n"))
    assert runner.run_once(s) == "partial"


def test_symlink_is_not_copied_out(env):
    tmp, s, _ = env
    submit(tmp, task="LINK")
    assert runner.run_once(s) == "failed"
    assert not (tmp / "q/outbox/j1/result.md").exists()


def test_dead_run_is_reported(env):
    tmp, s, _ = env
    (tmp / "q/running").mkdir()
    (tmp / "q/running/old.md").write_text("x")
    assert runner.run_once(s) is None
    assert report(tmp, "old")["blocker"] == "runner_died"


def test_reused_id_keeps_first_report(env):
    tmp, s, _ = env
    submit(tmp)
    runner.run_once(s)
    submit(tmp)
    assert runner.run_once(s) is None
    assert report(tmp)["state"] == "done"
    assert report(tmp, "j1-rejected-2")["state"] == "rejected"


def test_queue_may_not_sit_inside_work_root(env):
    tmp, _, _ = env
    cfg = json.loads((tmp / "c.json").read_text())
    cfg["nightshift"]["root"] = str(tmp / "work" / "q")
    (tmp / "bad.json").write_text(json.dumps(cfg))
    with pytest.raises(ValueError):
        runner.settings(str(tmp / "bad.json"))
