from __future__ import annotations

import json
import os
import stat
from datetime import datetime
from pathlib import Path

import pytest

from minions.errors import HandoffInvalid, HandoffRefused, QueueError
from orchestra.queue import Queue, format_plan, map_state

FAKE = Path(__file__).resolve().parent / "fake_pueue.py"
TLDR = "TLDR: Did the step, because it was asked; the checks pass."
NOON = datetime(2026, 1, 5, 12, 0).timestamp()


def cfg(tmp_path, bin_=None):
    return {"queue": {"pueue_config": str(tmp_path / "pueue.yml"), "state_dir": str(tmp_path / "state"),
                      "pueue_bin": bin_ or str(FAKE)},
            "hosts": {
                "host-a": {"reach": "local", "memory_gb": 24, "lanes": {
                    "lane-a": {"parallel": 2, "runner": ["worker-run"], "allows": ["low", "personal"],
                               "priority_holder": {"lane": "lane-b", "cap": 1}}}},
                "host-b": {"reach": "ssh:host-b", "memory_gb": 32, "sandbox": True, "lanes": {
                    "lane-b": {"parallel": 3, "runner": ["worker-run", "--fast"]}}}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    os.chmod(FAKE, os.stat(FAKE).st_mode | stat.S_IXUSR)
    state = tmp_path / "pueue-state.json"
    monkeypatch.setenv("FAKE_PUEUE_STATE", str(state))
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "ledger.jsonl"))
    c = cfg(tmp_path)
    cp = tmp_path / "cfg.json"
    cp.write_text(json.dumps(c))
    q = Queue.from_config(str(cp), now=lambda: NOON)
    return q, state, tmp_path


def calls(state):
    return json.loads(state.read_text())["calls"]


def set_status(state, tid, status):
    s = json.loads(state.read_text())
    s["tasks"][str(tid)]["status"] = status
    state.write_text(json.dumps(s))


def hand(tmp_path, i, **kw):
    h = {"id": i, "goal": "Do a thing", "inputs": ["in.txt"], "done_when": ["file exists"], "authority": 1,
         "lane": "lane-a", "results_to": str(tmp_path / "results" / f"{i}.json"), "privacy_class": "low",
         "submitted_by": "session-x"}
    h.update(kw)
    return h


def code(tmp_path, i, **kw):
    return hand(tmp_path, i, authority=2, branch="lane-a/topic", repo="/srv/repos/demo",
                test_command=["python", "-m", "pytest", "-q"], **kw)


def write_result(h, **kw):
    r = {"id": h["id"], "status": "done", "summary_tldr": TLDR, "artifacts": []}
    r.update(kw)
    p = Path(h["results_to"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(r))


def ledger_rows(tmp_path):
    p = tmp_path / "ledger.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_submit_creates_groups_and_uses_fixed_argv(env):
    q, state, tp = env
    q.submit(hand(tp, "j1"))
    cs = calls(state)
    assert all(c["config"] == str(tp / "pueue.yml") for c in cs)       # -c is always passed
    verbs = [c["argv"][:2] if c["argv"][0] == "group" else c["argv"][:1] for c in cs]
    assert ["group", "add"] in verbs and ["add"] in verbs
    s = json.loads(state.read_text())
    assert s["groups"]["lane-a"]["parallel_tasks"] == 2 and s["groups"]["lane-b"]["parallel_tasks"] == 3
    t = s["tasks"]["0"]
    assert t["group"] == "lane-a" and t["argv"] == ["worker-run", str(tp / "state" / "handoffs" / "j1.json")]
    assert "Do a thing" not in json.dumps(cs)                          # handoff text never reaches the command line


def test_remote_lane_uses_ssh_alias(env):
    q, state, tp = env
    q.submit(hand(tp, "j1", lane="lane-b"))
    argv = json.loads(state.read_text())["tasks"]["0"]["argv"]
    assert argv[:4] == ["ssh", "-o", "BatchMode=yes", "host-b"] and argv[4:6] == ["worker-run", "--fast"]


def test_after_maps_to_pueue_dependencies(env):
    q, state, tp = env
    q.submit(hand(tp, "j1"))
    q.submit(hand(tp, "j2"))
    q.submit(hand(tp, "j3", after=["j1", "j2"]))
    assert json.loads(state.read_text())["tasks"]["2"]["dependencies"] == [0, 1]
    with pytest.raises(HandoffInvalid):
        q.submit(hand(tp, "j4", after=["nope"]))


def test_refusals_never_reach_pueue(env):
    q, state, tp = env
    for bad, exc in [(hand(tp, "a1", authority=3), HandoffRefused),
                     (hand(tp, "a2", authority=2), HandoffInvalid),
                     (hand(tp, "a3", authority=2, branch="main"), HandoffInvalid),
                     (hand(tp, "a4", authority=2, branch="lane-b/x"), HandoffInvalid),
                     (hand(tp, "a5", lane="nowhere"), HandoffRefused),
                     (hand(tp, "a6", privacy_class="restricted"), HandoffRefused),
                     (hand(tp, "a7", unknown=1), HandoffInvalid)]:
        with pytest.raises(exc):
            q.submit(bad)
    assert not state.exists()
    q.submit(hand(tp, "ok"))
    with pytest.raises(HandoffInvalid):
        q.submit(hand(tp, "ok"))                                        # no duplicate ids


def test_lane_parallelism_follows_priority_holder(env):
    q, state, tp = env
    q.submit(hand(tp, "j1"))
    q.submit(hand(tp, "b1", lane="lane-b"))
    set_status(state, 1, {"Running": {}})
    q.status()
    assert json.loads(state.read_text())["groups"]["lane-a"]["parallel_tasks"] == 1    # capped while lane-b runs
    set_status(state, 1, {"Done": {"result": "Success"}})
    q.status()
    assert json.loads(state.read_text())["groups"]["lane-a"]["parallel_tasks"] == 2


def test_status_states_and_result_with_ledger_row(env):
    q, state, tp = env
    h = hand(tp, "j1")
    q.submit(h)
    assert q.status()[0]["state"] == "queued"
    set_status(state, 0, {"Running": {}})
    assert q.status("j1")[0]["state"] == "running"
    with pytest.raises(QueueError):
        q.result("j1")
    write_result(h)
    set_status(state, 0, {"Done": {"result": "Success"}})
    assert q.status()[0]["state"] == "done"
    assert q.result("j1")["status"] == "done"
    q.status()
    rows = ledger_rows(tp)
    assert len(rows) == 1                                               # one row per job, even after repeated status
    r = rows[0]
    assert r["what"] == "queue_job" and r["worker"] == "lane-a" and r["host"] == "host-a" and r["check"]["passed"]
    assert "Do a thing" not in json.dumps(r) and r["tldr"].startswith("Ran queue_job on lane-a")


def test_code_job_result_without_tests_is_rejected_and_replaced(env):
    q, state, tp = env
    h = code(tp, "c1")
    q.submit(h)
    write_result(h, branch="lane-a/topic", diff_stat={"files": 1, "insertions": 2, "deletions": 0})
    set_status(state, 0, {"Done": {"result": "Success"}})
    assert q.status()[0]["state"] == "failed"
    res = q.result("c1")
    assert res["status"] == "failed" and "result check" in res["summary_tldr"]
    assert Path(h["results_to"] + ".rejected").is_file()                # the bad file is kept for the human
    r = ledger_rows(tp)[0]
    assert r["task_class"] == "code" and r["check"] == {"passed": False, "kind": "MINION_RESULT_REJECTED"}


def test_valid_code_result_accepted(env):
    q, state, tp = env
    h = code(tp, "c1")
    q.submit(h)
    write_result(h, branch="lane-a/topic", diff_stat={"files": 1, "insertions": 2, "deletions": 0},
                 tests={"command": "python -m pytest -q", "passed": 4, "failed": 0})
    set_status(state, 0, {"Done": {"result": "Success"}})
    assert q.status()[0]["state"] == "done" and ledger_rows(tp)[0]["check"]["passed"] is True


def test_no_result_file_and_failed_process(env):
    q, state, tp = env
    q.submit(hand(tp, "j1"))
    h2 = hand(tp, "j2")
    q.submit(h2)
    write_result(h2)                                                    # claims done, but the process failed
    set_status(state, 0, {"Done": {"result": "Success"}})
    set_status(state, 1, {"Done": {"result": {"Failed": 2}}})
    assert [s["state"] for s in q.status()] == ["failed", "failed"]
    assert "no result" in q.result("j1")["summary_tldr"] or "wrote no result" in q.result("j1")["summary_tldr"]
    assert "process failed" in q.result("j2")["summary_tldr"]
    assert sorted(r["error"] for r in ledger_rows(tp)) == ["no_result", "pueue_failed"]


def test_dependency_failed(env):
    q, state, tp = env
    q.submit(hand(tp, "j1"))
    set_status(state, 0, {"Done": {"result": "DependencyFailed"}})
    q.status()
    assert "waits for failed" in q.result("j1")["summary_tldr"]


def test_pueue_errors_surface(env, monkeypatch):
    q, state, tp = env
    monkeypatch.setenv("FAKE_PUEUE_FAIL", "status")
    with pytest.raises(QueueError):
        q.submit(hand(tp, "j1"))
    q.bin = str(tp / "missing")
    with pytest.raises(QueueError):
        q.status()


def test_map_state_forms():
    assert map_state("Queued")[0] == "queued" and map_state({"Paused": {}})[0] == "paused"
    with pytest.raises(QueueError):
        map_state({"Weird": {}})


def test_format_plan():
    lines = format_plan([{"id": "j1", "verdict": "runs now", "lane": "lane-a", "host": "host-a", "why": ["slot 1 of 2"]}])
    assert lines == ["j1: runs now on lane lane-a (host host-a) because slot 1 of 2"]
