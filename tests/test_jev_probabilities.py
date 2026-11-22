"""`min_probability`: the classify shortcut and route_task threshold probabilities[label] when it is set, and fail
closed (escalate) when the probability is missing, malformed or low, however high the confidence is. Unset, nothing
changes (those cases are covered by test_cloud.py and test_route_task.py)."""
import json

import pytest

from minions import backends, decision, ledger, ratelimit, route_task as rt, tools
from minions.config import Roster
from minions.errors import BadConfig, BadInput
from minions.router import shortcut_escalates

LABELS = ["positive", "negative"]
KEY = "MINION_TEST_KEY"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    ratelimit.reset()
    monkeypatch.setenv(KEY, "secret-test-key")
    monkeypatch.setattr(backends.time, "sleep", lambda s: None)


def reply(label, conf=0.99, probs="default"):
    body = {"type": "choice", "choice": label}
    if conf is not None:
        body["confidence"] = conf
    if probs == "default":
        probs = {label: 0.97}
    if probs is not None:
        body["probabilities"] = probs
    return 200, {"answers": {"label": body}, "usage": {"input_tokens": 9, "output_tokens": 1}}


def model(fake, name):
    return {"backend": "systemone", "base_url": fake.url, "model": name, "kind": "decision", "cloud": True,
            "key_env": KEY, "timeout": 5}


def shortcut(fake, **sc):
    return Roster.from_dict({"models": {"l": {"backend": "lmstudio", "base_url": fake.url, "model": "l", "timeout": 5},
                                        "d": model(fake, "d")},
                             "routes": {"classify": {"fast": ["l"], "shortcut": {"model": "d", **sc}}}}, meta=True)


def dcfg(fake):
    other = {"backend": "lmstudio", "base_url": "http://127.0.0.1:9/v1", "model": "l", "timeout": 5}
    return Roster.from_dict({"models": {"l": other, "d": model(fake, "d")}, "routes": {"classify": {"fast": ["d"]}}}).models["d"]


def L(label):
    return json.dumps({"label": label})


def test_run_keeps_the_old_pair_and_adds_probabilities(fake):
    cfg = dcfg(fake)
    fake.by_model["d"] = [reply("negative", 0.9, {"negative": 0.6, "positive": 0.4})]
    out = decision.run(cfg, "t", "bad", LABELS)
    label, conf = out
    assert (label, conf) == ("negative", 0.9) and out.p_choice == 0.6 and out.probabilities["positive"] == 0.4


@pytest.mark.parametrize("probs", [None, {}, {"positive": 0.9}, {"negative": "0.99"}, {"negative": 1.7},
                                   {"negative": -0.1}, {"negative": True}, {"negative": None}, ["negative"]])
def test_p_choice_is_none_for_missing_or_malformed(fake, probs):
    cfg = dcfg(fake)
    fake.by_model["d"] = [reply("negative", 0.99, probs)]
    assert decision.run(cfg, "t", "bad", LABELS).p_choice is None


@pytest.mark.parametrize("probs", [None, {}, {"positive": 0.99}, {"negative": "high"}, {"negative": 2}, {"negative": 0.6}])
def test_shortcut_with_min_probability_escalates_whatever_the_confidence(fake, probs):
    r = shortcut(fake, min_probability=0.9)
    fake.by_model.update(d=[reply("negative", 0.999, probs)], l=[L("positive")])
    out = tools.classify(r, "meh", LABELS, sensitive=False)
    assert out["_minion"]["shortcut"]["escalated"] is True and out["label"] == "positive"   # the voters answered


def test_shortcut_with_min_probability_answers_alone_when_p_is_high(fake):
    r = shortcut(fake, min_probability=0.9)
    fake.by_model.update(d=[reply("negative", 0.5, {"negative": 0.93, "positive": 0.07})])
    out = tools.classify(r, "bad", LABELS, sensitive=False)
    assert out["label"] == "negative" and out["_minion"]["shortcut"]["escalated"] is False
    assert fake.calls("l") == []   # low confidence did not matter: only p counts


def test_p_exactly_at_the_threshold_is_kept():
    assert shortcut_escalates(0.1, 0.9, 0.5, 0.9) is False
    assert shortcut_escalates(0.99, 0.8999, 0.5, 0.9) is True


def test_without_min_probability_confidence_decides_exactly_as_before(fake):
    r = shortcut(fake, min_confidence=0.9)
    fake.by_model.update(d=[reply("negative", 0.95, None)])   # no probabilities at all: still answers
    out = tools.classify(r, "bad", LABELS, sensitive=False)
    assert out["_minion"]["shortcut"]["escalated"] is False
    assert shortcut_escalates(0.89, 0.99, 0.9) is True and shortcut_escalates(None, 0.99, 0.9) is True


@pytest.mark.parametrize("sc", [{"min_probability": 0}, {"min_probability": 1.5}, {"min_probability": "x"},
                                {"min_probability": True}, {}, {"min_confidence": 0}])
def test_bad_shortcut_config_is_refused(fake, sc):
    with pytest.raises(BadConfig):
        shortcut(fake, **sc)


def test_both_numbers_reach_the_call_log_and_the_ledger(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("MINION_LOG", str(tmp_path / "calls.jsonl"))
    r = shortcut(fake, min_confidence=0.9, min_probability=0.8)
    fake.by_model.update(d=[reply("negative", 0.97, {"negative": 0.85})])
    tools.classify(r, "bad", LABELS, sensitive=False)
    row = json.loads((tmp_path / "calls.jsonl").read_text().splitlines()[0])
    assert row["shortcut_confidence"] == 0.97 and row["shortcut_p_choice"] == 0.85 and row["shortcut_min_probability"] == 0.8
    (lrow,) = ledger.read(p=tmp_path / "ledger.jsonl")
    assert lrow["confidence"] == 0.97 and lrow["p_choice"] == 0.85


def test_ledger_refuses_out_of_range_numbers():
    with pytest.raises(ledger.LedgerRowError):
        ledger.row(what="classify", p_choice=1.5, write=False)


# ---- route_task ----
def rt_roster(fake):
    other = {"backend": "lmstudio", "base_url": "http://127.0.0.1:9/v1", "model": "l", "timeout": 5}
    return Roster.from_dict({"models": {"l": other, "d": model(fake, "d")}, "routes": {"classify": {"fast": ["d"]}}})


def test_decide_with_min_probability_fails_closed():
    assert rt.decide("haiku", 0.99, 0.5, 0.95, 0.9) == ("haiku", None)
    assert rt.decide("haiku", 0.99, 0.5, 0.8, 0.9) == ("top_model", "low_probability")        # confidence high, p low
    for bad in (None, "0.99", 1.4, -1, True):
        assert rt.decide("haiku", 0.99, 0.5, bad, 0.9) == ("top_model", "no_probability")
    assert rt.decide("haiku", 0.3, 0.5, 0.95, 0.9) == ("haiku", None)                          # confidence ignored when p is used
    assert rt.decide("haiku", 0.3, 0.5) == ("top_model", "low_confidence")                      # unset: as before


@pytest.mark.parametrize("probs,reason", [(None, "no_probability"), ({}, "no_probability"), ({"haiku": 0.4}, "low_probability")])
def test_route_task_with_min_probability_escalates(fake, probs, reason):
    fake.by_model["d"] = [reply("haiku", 0.99, probs)]
    out = rt.route_task(rt_roster(fake), "find files", sensitive=False, min_probability=0.9)
    assert out["route"] == "top_model" and out["reason"] == reason and out["model_route"] == "haiku"


def test_route_task_reports_p_choice_and_validates_the_option(fake):
    fake.by_model["d"] = [reply("haiku", 0.4, {"haiku": 0.95})]
    out = rt.route_task(rt_roster(fake), "find files", sensitive=False, min_probability=0.9)
    assert out["route"] == "haiku" and out["p_choice"] == 0.95 and out["confidence"] == 0.4
    with pytest.raises(BadInput):
        rt.route_task(rt_roster(fake), "x", sensitive=False, min_probability=2)
