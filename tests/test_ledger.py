"""Ledger (stage 1): text-free rows, the closed schema, calllog compat, report, notes, the fit line. No live model."""
import json
import time

import pytest

from minions import calllog, ledger
from minions.errors import MinionError


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("MINION_LEDGER", raising=False)
    monkeypatch.setenv("MINION_LOG", str(tmp_path / "log.jsonl"))
    return tmp_path


def _lines(p):
    return [json.loads(x) for x in p.read_text().splitlines()]


def test_ledger_sits_next_to_log_and_env_overrides(env, monkeypatch):
    assert ledger.path() == env / "ledger.jsonl"
    monkeypatch.setenv("MINION_LEDGER", str(env / "x" / "l.jsonl"))
    assert ledger.path() == env / "x" / "l.jsonl"
    monkeypatch.delenv("MINION_LEDGER")
    monkeypatch.delenv("MINION_LOG")
    assert ledger.path() is None


def test_record_writes_old_line_unchanged_and_a_ledger_row(env):
    secret = "my private note about Anna"
    calllog.record("summarize", True, time.time() - 1, secret, {"fast": ["m1"]}, None,
                   {"prompt_tokens": 100, "completion_tokens": 20})
    old = _lines(env / "log.jsonl")[0]
    assert set(old) == {"ts", "tool", "sensitive", "chars", "latency_s", "fast", "prompt_tokens", "completion_tokens"}
    assert "tldr" not in old
    r = _lines(env / "ledger.jsonl")[0]
    assert r["kind"] == "call" and r["what"] == "summarize" and r["worker"] == "m1" and r["sensitive"] is True
    assert r["check"] == {"passed": True, "kind": None} and r["why"] == "route" and r["cost_est"] == 0.0
    assert r["tokens"] == {"prompt": 100, "completion": 20}
    assert "Anna" not in json.dumps(r) and secret not in json.dumps(r)
    assert r["tldr"].startswith("Ran summarize on m1 locally (private input), because ")


def test_log_off_means_no_ledger_and_ledger_only_works(tmp_path, monkeypatch):
    monkeypatch.delenv("MINION_LOG", raising=False)
    monkeypatch.delenv("MINION_LEDGER", raising=False)
    calllog.record("classify", False, time.time(), "t", {}, None)
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "only.jsonl"))
    calllog.record("classify", False, time.time(), "t", {"fast": ["m1"]}, None)
    assert len(_lines(tmp_path / "only.jsonl")) == 1 and not (tmp_path / "log.jsonl").exists()


def test_escalation_and_failure_fields(env):
    calllog.record("extract", False, time.time(), "t", {"fast": ["m1"], "judge": "j", "check_failures": ["MINION_EMPTY"]},
                   None)
    calllog.record("classify", False, time.time(), "t", None, "MINION_DOWN")
    a, b = _lines(env / "ledger.jsonl")
    assert a["why"] == "check_failed" and a["escalated_to"] == "j" and a["tried"] == ["m1", "j"]
    assert a["check"] == {"passed": True, "kind": "MINION_EMPTY"}
    assert b["error"] == "MINION_DOWN" and b["check"]["passed"] is False and b["why"] == "error"
    assert "failed with MINION_DOWN" in b["tldr"]


def test_cloud_cost_is_unknown_not_guessed(env):
    calllog.record("summarize", False, time.time(), "t", {"fast": ["cloud-m"]}, None, {"cloud": True, "prompt_tokens": 5})
    r = _lines(env / "ledger.jsonl")[0]
    assert r["cloud"] is True and "cost_est" not in r and "on a cloud model" in r["tldr"]


@pytest.mark.parametrize("bad", [
    {"what": "summarize", "text": "the whole input"},                       # unknown key
    {"what": "a sentence with spaces about Anna"},                          # free text in a string field
    {"what": "ok", "worker": "x" * 200},                                    # too long
    {"what": "ok", "tried": ["fine", "not fine, a sentence"]},              # free text in a list
    {"what": "ok", "check": {"passed": True, "kind": "free text here"}},    # free text in a nested field
    {"what": "ok", "why": "because I felt like it"},                        # outside the fixed vocabulary
    {"what": "ok", "tokens": {"prompt": "many"}},                           # wrong type
])
def test_free_text_rows_are_rejected(env, bad):
    kind = bad.pop("kind", "call")
    with pytest.raises((MinionError, TypeError)):
        ledger.row(kind, **bad)
    assert not (env / "ledger.jsonl").exists()


def test_validator_rejects_hand_edited_rows_and_tldr(env):
    good = ledger.row("call", what="classify", worker="m1", write=False)
    ledger.validate(good)
    for mut in ({"answer": "spam"}, {"tldr": "Anna wrote about her salary."}, {"kind": "other"}):
        with pytest.raises(ledger.LedgerRowError):
            ledger.validate({**good, **mut})
    with pytest.raises(ledger.LedgerRowError, match="MINION_LEDGER_ROW"):
        ledger.validate({k: v for k, v in good.items() if k != "id"})


def test_calllog_survives_a_bad_row(env, monkeypatch):
    def boom(*a, **k):
        raise ledger.LedgerRowError("x")
    monkeypatch.setattr(ledger, "call_row", boom)
    calllog.record("classify", False, time.time(), "t", {}, None)
    assert len(_lines(env / "log.jsonl")) == 1


def test_note_and_cli(env, capsys):
    assert ledger.main(["note", "--what", "summarize_note", "--could-have", "summarize"]) == 0
    assert ledger.main(["note", "--what", "rename_files", "--no-fit", "needs_shell"]) == 0
    assert ledger.main(["note", "--what", "this is a sentence"]) == 1       # refused, nothing written
    rows = _lines(env / "ledger.jsonl")
    assert [r["kind"] for r in rows] == ["note", "note"]
    assert rows[0]["tldr"] == "Did summarize_note without a minion, because a minion (summarize) would have fit; noted as a hole."
    with pytest.raises(ledger.LedgerRowError):
        ledger.note("x", could_have="summarize", no_fit="y")


def test_fit_line_rendered_from_rows(env):
    assert ledger.fit_line([]) == "Minions: no fit: no steps recorded"
    calllog.record("summarize", True, time.time(), "t", {"fast": ["m1"]}, None)
    calllog.record("summarize", True, time.time(), "t", {"fast": ["m1"]}, None)
    calllog.record("classify", True, time.time(), "t", None, "MINION_DOWN")     # a failed call is not "used"
    ledger.note("draft_commit", could_have="commit_message")
    ledger.note("move_files", no_fit="needs_shell")
    line = ledger.fit_line(ledger.read())
    assert line == ("Minions: used summarize; could have done draft_commit with commit_message; "
                    "no fit: needs_shell")
    assert ledger.fit_line(ledger.read(since=time.time() + 100)) == "Minions: no fit: no steps recorded"


def test_report_without_ledger_is_unchanged_and_with_ledger_adds_a_key(env):
    assert "ledger" not in calllog.report()
    calllog.record("summarize", False, time.time(), "t", {"fast": ["m1"]}, None)
    (env / "ledger.jsonl").unlink()
    assert "ledger" not in calllog.report() and calllog.report()["calls"] == 1
    calllog.record("classify", False, time.time(), "t", {"fast": ["m1"], "judge": "j"}, None)
    ledger.note("x_step", could_have="classify")
    rep = calllog.report()
    assert rep["calls"] == 2 and rep["ledger"]["calls"] == 1 and rep["ledger"]["escalated"] == 1
    assert rep["ledger"]["by_worker"] == {"m1": 1}
    assert rep["ledger"]["notes"]["could_have"] == {"x_step:classify": 1}


def test_report_from_ledger_alone(tmp_path, monkeypatch):
    monkeypatch.delenv("MINION_LOG", raising=False)
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "l.jsonl"))
    calllog.record("classify", True, time.time(), "t", {"fast": ["m1"]}, None)
    rep = calllog.report()
    assert rep["calls"] == 1 and rep["by_tool"] == {"classify": 1} and rep["ledger"]["check_passed"] == 1
