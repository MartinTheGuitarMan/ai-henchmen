from __future__ import annotations

import json
import os
import stat

import pytest

from orchestra import cli
from test_queue import FAKE, NOON, cfg, hand, set_status, write_result  # noqa: F401


@pytest.fixture
def cc(tmp_path, monkeypatch):
    os.chmod(FAKE, os.stat(FAKE).st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_PUEUE_STATE", str(tmp_path / "ps.json"))
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "ledger.jsonl"))
    monkeypatch.delenv("MINION_CONFIG", raising=False)
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg(tmp_path)))
    return str(p), tmp_path


def test_check_and_plan_make_no_pueue_call(cc, capsys):
    p, tp = cc
    assert cli.main(["--config", p, "check"]) == 0
    assert "ok: 2 lane(s)" in capsys.readouterr().out
    h = tp / "h1.json"
    h.write_text(json.dumps(hand(tp, "j1")))
    h2 = tp / "h2.json"
    h2.write_text(json.dumps(hand(tp, "j2", lane="lane-b", after=["j1"])))
    assert cli.main(["--config", p, "plan", str(h), str(h2), "--at", "12:00"]) == 0
    out = capsys.readouterr().out
    assert "j1: runs now on lane lane-a (host host-a)" in out and "j2: waits on lane lane-b" in out
    assert not (tp / "ps.json").exists()


def test_submit_status_result_roundtrip(cc, capsys, monkeypatch):
    p, tp = cc
    monkeypatch.setenv("MINION_CONFIG", p)
    h = hand(tp, "j1")
    f = tp / "h.json"
    f.write_text(json.dumps(h))
    assert cli.main(["submit", str(f)]) == 0
    assert "queued j1 on lane lane-a" in capsys.readouterr().out
    write_result(h)
    set_status(tp / "ps.json", 0, {"Done": {"result": "Success"}})
    assert cli.main(["status"]) == 0
    assert "j1\tlane-a\tdone" in capsys.readouterr().out
    assert cli.main(["result", "j1"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "done"


def test_errors_exit_1_and_authority_3_refused(cc, capsys):
    p, tp = cc
    f = tp / "h.json"
    f.write_text(json.dumps(hand(tp, "j1", authority=3)))
    assert cli.main(["--config", p, "submit", str(f)]) == 1
    assert "MINION_HANDOFF_REFUSED" in capsys.readouterr().err
    assert cli.main(["--config", p, "submit", str(tp / "missing.json")]) == 1
    assert cli.main(["check"]) == 1                                    # no config given
    assert "MINION_BAD_CONFIG" in capsys.readouterr().err
