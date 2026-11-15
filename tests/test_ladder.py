"""Escalation ladder: criteria in docs/escalation-criteria.md (A scored set, B hippo, C planted bad output,
D no leaks, E end to end, F unchanged default, G policy validation). Invented data only."""
import json

import pytest

from minions import ladder, ledger, tools
from minions.config import Roster
from minions.errors import (BackendError, BadInput, Busy, EmptyValue, LoadFailed, MinionDown, NoQuorum, NotInSource,
                            RateLimited, SchemaError)
from minions.ladder import Policy, climb

OK = {"label": "billing"}


def exc(kind):
    return {"schema": SchemaError("bad json"), "notinsrc": NotInSource("value not in source"),
            "noquorum": NoQuorum("no quorum"), "empty": EmptyValue("empty"), "soft": RateLimited("429"),
            "busy": Busy("busy"), "down": MinionDown("down"), "backend": BackendError("500"),
            "load": LoadFailed("load"), "bad": BadInput("bad")}[kind]


class Clock:
    def __init__(self):
        self.t, self.k = 0.0, 0


def run(script, *, policy=None, sensitive=False, has_judge=True):
    """script: level -> list of outcomes. An outcome is a kind ("ok" or an exc() key) or (kind, seconds, tokens)."""
    c, calls = Clock(), []
    script = {k: list(v) for k, v in script.items()}

    def attempt(level):
        calls.append(level)
        o = script[level].pop(0)
        kind, secs, toks = (o, 0, 0) if isinstance(o, str) else o
        c.t += secs
        c.k += toks
        if kind == "ok":
            return dict(OK), {"fast": ["m"]}
        if kind == "emptyout":
            return {"label": ""}, {}
        raise exc(kind)

    res = climb(policy or Policy(), "classify", attempt, sensitive=sensitive, has_judge=has_judge,
                usage=lambda: c.k, clock=lambda: c.t)
    return res, calls


F = "schema"
# (id, script, policy kwargs, sensitive, has_judge, expected)
#   expected: ("ok", level) | ("esc", target, reason) | ("raise", code) | ("stop", "privacy"|"escalation_exhausted", code)
SCENARIOS = [
    ("all-pass", {"minion": ["ok"]}, {}, False, True, ("ok", "minion")),
    ("one-fail-then-pass", {"minion": [F, "ok"]}, {}, False, True, ("ok", "minion")),
    ("two-fail-up-to-judge", {"minion": [F, F], "judge": ["ok"]}, {}, False, True, ("ok", "judge")),
    ("all-local-fail", {"minion": [F, F], "judge": [F, F]}, {}, False, True, ("esc", "haiku", "MINION_SCHEMA x2")),
    ("no-judge-skips-level", {"minion": [F, F]}, {}, False, False, ("esc", "haiku", "MINION_SCHEMA x2")),
    ("sensitive-no-judge-stops", {"minion": [F, F]}, {}, True, False, ("stop", "privacy", "MINION_SCHEMA")),
    ("sensitive-with-judge-stops", {"minion": [F, F], "judge": [F, F]}, {}, True, True, ("stop", "privacy", "MINION_SCHEMA")),
    ("sensitive-judge-ok", {"minion": [F, F], "judge": ["ok"]}, {}, True, True, ("ok", "judge")),
    ("soft-propagates", {"minion": ["soft"]}, {}, False, True, ("raise", "MINION_RATE_LIMITED")),
    ("busy-propagates", {"minion": [F, "busy"]}, {}, False, True, ("raise", "MINION_BUSY")),
    ("down-propagates", {"minion": ["down"]}, {}, False, True, ("raise", "MINION_DOWN")),
    ("backend-propagates", {"minion": ["backend"]}, {}, False, True, ("raise", "MINION_BACKEND_ERROR")),
    ("load-propagates", {"minion": ["load"]}, {}, False, True, ("raise", "MINION_LOAD_FAILED")),
    ("bad-input-propagates", {"minion": ["bad"]}, {}, False, True, ("raise", "MINION_BAD_INPUT")),
    ("hard-after-counted-failure", {"minion": [F, F], "judge": [F, "down"]}, {}, False, True, ("raise", "MINION_DOWN")),
    ("mixed-codes-last-wins", {"minion": ["notinsrc", "empty"], "judge": ["noquorum", "noquorum"]}, {}, False, True,
     ("esc", "haiku", "MINION_NO_QUORUM x2")),
    ("fpl-1", {"minion": [F], "judge": [F]}, {"failures_per_level": 1}, False, True, ("esc", "haiku", "MINION_SCHEMA x1")),
    ("fpl-3-pass-on-third", {"minion": [F, F, "ok"]}, {"failures_per_level": 3}, False, True, ("ok", "minion")),
    ("fpl-3-all-fail", {"minion": [F] * 3, "judge": [F] * 3}, {"failures_per_level": 3}, False, True,
     ("esc", "haiku", "MINION_SCHEMA x3")),
    ("custom-ladder-sonnet", {"minion": [F, F]}, {"ladder": ["minion", "sonnet"]}, False, True,
     ("esc", "sonnet", "MINION_SCHEMA x2")),
    ("custom-ladder-top", {"minion": [F, F], "judge": [F, F]}, {"ladder": ["minion", "judge", "top_model"]}, False, True,
     ("esc", "top_model", "MINION_SCHEMA x2")),
    ("local-only-ladder-exhausted", {"minion": [F, F], "judge": [F, F]}, {"ladder": ["minion", "judge"]}, False, True,
     ("stop", "escalation_exhausted", "MINION_SCHEMA")),
    ("level-seconds-budget", {"minion": [("schema", 400, 0)], "judge": ["ok"]}, {}, False, True, ("ok", "judge")),
    ("level-token-budget", {"minion": [("schema", 1, 60000)], "judge": ["ok"]}, {}, False, True, ("ok", "judge")),
    ("level-budget-counts-two", {"minion": [("schema", 400, 0)], "judge": [F, F]}, {}, False, True,
     ("esc", "haiku", "MINION_SCHEMA x2")),
    ("total-cap", {"minion": [("schema", 1000, 0)], "judge": ["ok"]}, {}, False, True,
     ("stop", "escalation_exhausted", "MINION_SCHEMA")),
    ("overshoot-but-checked-is-kept", {"minion": [("ok", 500, 0)]}, {}, False, True, ("ok", "minion")),
    ("empty-answer-counts", {"minion": ["emptyout", "emptyout"], "judge": ["ok"]}, {}, False, True, ("ok", "judge")),
    ("empty-answer-reason", {"minion": ["emptyout", "emptyout"], "judge": ["emptyout", "emptyout"]}, {}, False, True,
     ("esc", "haiku", "MINION_EMPTY x2")),
]


@pytest.mark.parametrize("sid,script,pol,sens,judge,expect", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_scored_scenarios(sid, script, pol, sens, judge, expect):
    policy = Policy.from_dict(pol)
    if expect[0] == "ok":
        (state, out, _), _ = run(script, policy=policy, sensitive=sens, has_judge=judge)
        assert state == "ok" and out == OK
        # the answer came from the expected level: no attempt of a higher level ran
        _, calls = run(script, policy=policy, sensitive=sens, has_judge=judge)
        assert calls[-1] == expect[1]
    elif expect[0] == "esc":
        (state, res, _), _ = run(script, policy=policy, sensitive=sens, has_judge=judge)
        assert state == "escalate" and res["escalate"] == expect[1] and res["reason"] == expect[2]
        assert set(res) == {"escalate", "reason", "attempts"}
        assert all(set(a) == {"level", "error"} for a in res["attempts"])
    elif expect[0] == "raise":
        with pytest.raises(Exception) as ei:
            run(script, policy=policy, sensitive=sens, has_judge=judge)
        assert ei.value.code == expect[1] and not hasattr(ei.value, "ladder")
    else:
        with pytest.raises(Exception) as ei:
            run(script, policy=policy, sensitive=sens, has_judge=judge)
        assert ei.value.code == expect[2] and ei.value.ladder == expect[1]
        assert f"[ladder: {expect[1]}]" in str(ei.value)


def test_scenario_set_size():
    assert len(SCENARIOS) >= 24


def test_never_returns_an_answer_after_failing_the_last_level():
    # a failure at every level never produces ("ok", ...)
    for judge in (True, False):
        (state, res, _), _ = run({"minion": [F, F], "judge": [F, F]}, has_judge=judge)
        assert state == "escalate" and "label" not in res


def test_attempt_counts_exact():
    _, calls = run({"minion": [F, F], "judge": [F, F]})
    assert calls == ["minion", "minion", "judge", "judge"]


# ---------- G policy validation ----------
@pytest.mark.parametrize("bad", [
    {"ladder": ["minion", "opus"]}, {"ladder": ["haiku", "minion"]}, {"ladder": []}, {"ladder": ["minion", "minion"]},
    {"failures_per_level": 0}, {"failures_per_level": 9}, {"failures_per_level": True},
    {"budgets": {"minion": {"seconds": -1}}}, {"budgets": {"nope": {"seconds": 1}}},
    {"total": {"tokens": 0}}, {"allow_cloud_for_sensitive": True}, {"privacy": False}, "text", [],
])
def test_bad_policies_are_refused(bad):
    from minions.errors import BadConfig
    with pytest.raises(BadConfig):
        Policy.from_dict(bad)


def test_policy_from_env(monkeypatch, tmp_path):
    monkeypatch.delenv("MINION_ESCALATION", raising=False)
    assert Policy.from_env() is None
    monkeypatch.setenv("MINION_ESCALATION", '{"failures_per_level": 3}')
    assert Policy.from_env().failures_per_level == 3
    f = tmp_path / "p.json"
    f.write_text('{"ladder": ["minion", "sonnet"]}')
    monkeypatch.setenv("MINION_ESCALATION", str(f))
    assert Policy.from_env().ladder == ("minion", "sonnet")
    monkeypatch.setenv("MINION_ESCALATION", "{nope")
    from minions.errors import BadConfig
    with pytest.raises(BadConfig):
        Policy.from_env()


# ---------- tool-level tests with the fake backend ----------
JUDGE_REQUESTS = 4   # two judge-level attempts, each a reasoning call plus its one internal retry
MAIN_MESSAGE = ("MINION_NOT_IN_SOURCE: j: reasoning model failed validation after one retry: MINION_NOT_IN_SOURCE: "
                "required field 'carrier' 'Hippo Freight' is not in the source")
SECRET = "SECRET-ZEBRA-4471"
ORDER = f"Order 5521 ships on 2026-11-03 to Malmö. Internal note: {SECRET}."
SCHEMA = {"type": "object", "properties": {"order": {"type": "string"}, "carrier": {"type": "string"}},
          "required": ["order", "carrier"]}   # the source names no carrier


def with_judge(fake):
    models = {"f1": {"backend": "lmstudio", "base_url": fake.url, "model": "f1", "timeout": 5},
              "j": {"backend": "lmstudio", "base_url": fake.url, "model": "j", "kind": "reasoning", "timeout": 5}}
    return Roster.from_dict({"models": models, "routes": {"extract": {"fast": ["f1"], "judge": "j"},
                                                           "summarize": {"fast": ["f1"], "judge": "j"},
                                                           "classify": {"fast": ["f1"], "judge": "j"}}})


@pytest.fixture
def led(tmp_path, monkeypatch):
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "ledger.jsonl"))
    monkeypatch.delenv("MINION_LOG", raising=False)
    monkeypatch.setenv("MINION_ESCALATION", "{}")
    return tmp_path / "ledger.jsonl"


def rows(p):
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


INVENTED = json.dumps({"order": "5521", "carrier": "Hippo Freight"})   # the invented entity


def test_e2e_always_failing_minion_climbs_exactly_as_configured(fake, led):
    fake.dynamic = lambda body: INVENTED
    out = tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=False)
    assert set(out) == {"escalate", "reason", "attempts"}
    assert out["escalate"] == "haiku" and out["reason"] == "MINION_NOT_IN_SOURCE x2"
    assert [a["level"] for a in out["attempts"]] == ["minion", "minion", "judge", "judge"]
    models = [b["model"] for _, b in fake.requests]
    assert models.count("f1") == 4            # one fast call per attempt, four attempts
    assert models.count("j") == JUDGE_REQUESTS   # two judge attempts, each a reasoning call plus one internal retry
    r = [x for x in rows(led) if x.get("rung")]
    # one row per attempt, then one terminal row that records the move up
    assert [x["rung"] for x in r] == ["minion", "minion", "judge", "judge", "judge"]
    assert r[-1]["escalated_to"] == "haiku" and r[-1]["why"] == "escalated"
    assert all(x["why"] == "check_failed" for x in r[:4])
    assert all(x["kind"] == "call" for x in r)


def test_hippo_invented_value_never_reaches_the_caller(fake, led):
    fake.dynamic = lambda body: INVENTED
    out = tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=False)
    assert "Hippo" not in json.dumps(out)
    assert "Hippo" not in led.read_text()


def test_sensitive_stops_with_privacy_and_never_escalates(fake, led):
    fake.dynamic = lambda body: INVENTED
    with pytest.raises(NotInSource) as ei:
        tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=True)
    assert "[ladder: privacy]" in str(ei.value) and ei.value.ladder == "privacy"
    assert any(x.get("why") == "privacy_stop" for x in rows(led))


def test_no_text_leaks_into_result_ledger_or_rows(fake, led):
    fake.dynamic = lambda body: json.dumps({"order": SECRET + "-X", "carrier": SECRET + "-Y"})
    out = tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=False)
    blob = json.dumps(out) + led.read_text()
    assert SECRET not in blob and "Malm" not in blob
    # a sensitive run: the raised message may carry the code and message of the check, but never the source text
    with pytest.raises(SchemaError) as ei:
        tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=True)
    assert "Internal note" not in str(ei.value)
    assert SECRET not in led.read_text()


def test_ledger_rows_stay_closed_and_text_free():
    with pytest.raises(Exception):
        ledger.row("call", what="extract", rung="a sentence with spaces")
    with pytest.raises(Exception):
        ledger.validate({"ts": 1, "id": "call-1", "kind": "call", "what": "x", "tldr": "t", "answer": "free text"})
    r = ledger.row("call", what="extract", rung="minion", why="budget", check={"passed": False, "kind": "MINION_BUDGET"},
                   write=False)
    assert r["tldr"].startswith("Ran extract on the minion level locally, because a level budget was used up")


# ---------- C planted bad output: each counts as exactly one failure and never reaches the caller ----------
PLANTS = [
    ("invented-value", "extract", {"order": "5521", "carrier": "Hippo Freight"}),
    ("empty-answer", "extract", {"order": "", "carrier": ""}),
    ("schema-invalid", "extract", "not json at all"),
    ("label-outside-enum", "classify", {"label": "refund-hippo"}),
    ("invented-number", "summarize", {"summary": "The order ships in 9931 boxes."}),
    ("too-long", "summarize", {"summary": " ".join(["word"] * 80)}),
]


@pytest.mark.parametrize("pid,tool,reply", PLANTS, ids=[p[0] for p in PLANTS])
def test_planted_bad_output_is_one_counted_failure_and_never_returned(fake, led, pid, tool, reply):
    body = reply if isinstance(reply, str) else json.dumps(reply)
    fake.dynamic = lambda b: body
    r = with_judge(fake)
    if tool == "extract":
        out = tools.extract(r, ORDER, SCHEMA, sensitive=False)
    elif tool == "classify":
        out = tools.classify(r, "Please refund my invoice", ["billing", "tech"], sensitive=False)
    else:
        out = tools.summarize(r, ORDER, max_words=20, sensitive=False)
    assert "escalate" in out and out["attempts"][0]["level"] == "minion"
    assert len(out["attempts"]) == 4          # two failures at minion, two at judge, nothing slipped through
    assert "Hippo" not in json.dumps(out) and "9931" not in json.dumps(out)


# ---------- F unchanged default ----------
def test_default_without_policy_raises_the_same_error_as_before(fake, tmp_path, monkeypatch):
    monkeypatch.delenv("MINION_ESCALATION", raising=False)
    fake.dynamic = lambda body: INVENTED
    with pytest.raises(NotInSource) as ei:
        tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=False)
    assert not hasattr(ei.value, "ladder") and "[ladder" not in str(ei.value)


def test_composites_never_return_an_escalate_dict(fake, led):
    fake.dynamic = lambda body: json.dumps({"label": "nope"})
    out = tools.classify_batch(with_judge(fake), [{"id": "a", "text": "text one"}, {"id": "b", "text": "text two"}], ["billing", "tech"],
                               sensitive=False)
    assert all("escalate" not in r for r in out["results"]) and out["failed"] == 2


# ---------- review fixes (2026-11-15) ----------
def test_tag_with_no_label_is_a_valid_answer_not_a_failure(fake, led):
    fake.dynamic = lambda body: json.dumps({"labels": []})
    out = tools.tag(with_judge(fake), "Nothing relevant here.", ["billing", "tech"], max_labels=2, sensitive=False)
    assert out == {"labels": []}
    assert len(fake.requests) == 1


OPT = {"type": "object", "properties": {"carrier": {"type": "string"}}}   # optional only


def test_extract_with_only_optional_fields_none_in_source_is_valid(fake, led):
    fake.dynamic = lambda body: json.dumps({"carrier": ""})
    out = tools.extract(with_judge(fake), ORDER, OPT, sensitive=False)
    assert "escalate" not in out and len(fake.requests) == 1


def test_empty_summary_still_counts_as_failure(fake, led):
    fake.dynamic = lambda body: json.dumps({"summary": ""})
    out = tools.summarize(with_judge(fake), ORDER, max_words=20, sensitive=False)
    assert "escalate" in out


def test_ladder_without_a_local_level_is_refused():
    from minions.errors import BadConfig
    for lad in (["haiku"], ["sonnet", "top_model"]):
        with pytest.raises(BadConfig):
            Policy.from_dict({"ladder": lad})


def test_judge_only_ladder_on_a_route_without_judge_is_exhausted_not_escalated():
    policy = Policy.from_dict({"ladder": ["judge", "haiku"]})
    with pytest.raises(Exception) as ei:
        run({}, policy=policy, has_judge=False)
    assert ei.value.ladder == "escalation_exhausted" and ei.value.code == "MINION_BUDGET"


def test_sensitive_no_local_level_run_is_exhausted_and_logs_no_wrapped_rung(monkeypatch, tmp_path):
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "l.jsonl"))
    policy = Policy.from_dict({"ladder": ["judge", "haiku"]})
    with pytest.raises(Exception) as ei:
        climb(policy, "classify", lambda l: (_ for _ in ()).throw(AssertionError("must not run")),
              sensitive=True, has_judge=False)
    assert ei.value.ladder == "escalation_exhausted"
    row = rows(tmp_path / "l.jsonl")[0]
    assert row["why"] == "escalation_exhausted" and "rung" not in row


def test_e2e_judge_request_count_is_exact(fake, led):
    fake.dynamic = lambda body: INVENTED
    tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=False)
    models = [b["model"] for _, b in fake.requests]
    assert models.count("f1") == 4 and models.count("j") == JUDGE_REQUESTS


def test_sensitive_error_message_carries_no_source_text(fake, led):
    fake.dynamic = lambda body: INVENTED
    with pytest.raises(NotInSource) as ei:
        tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=True)
    assert SECRET not in str(ei.value) and "Malm" not in str(ei.value) and "2026-11-03" not in str(ei.value)
    assert SECRET not in led.read_text()


def test_default_error_message_is_exactly_the_old_one(fake, monkeypatch):
    monkeypatch.delenv("MINION_ESCALATION", raising=False)
    fake.dynamic = lambda body: INVENTED
    with pytest.raises(NotInSource) as ei:
        tools.extract(with_judge(fake), ORDER, SCHEMA, sensitive=False)
    # the message main produces for the same call (captured from main before the ladder existed)
    assert str(ei.value) == MAIN_MESSAGE


def test_summarize_url_and_tag_batch_never_return_escalate(fake, led, monkeypatch):
    from minions import fetch
    monkeypatch.setattr(fetch, "fetch", lambda url: (url, "text/plain", b"Order 5521 ships to Malmo."))
    monkeypatch.setattr(fetch, "page_text", lambda c, r: r.decode())
    fake.dynamic = lambda body: json.dumps({"summary": "It ships in 9931 boxes."})
    with pytest.raises(SchemaError):
        tools.summarize_url(with_judge(fake), "https://example.com/a", sensitive=False)
    fake.dynamic = lambda body: "not json"
    r = Roster.from_dict({"models": {"f1": {"backend": "lmstudio", "base_url": fake.url, "model": "f1", "timeout": 5}},
                          "routes": {"tag": {"fast": ["f1"]}}})
    out = tools.tag_batch(r, [{"id": "a", "text": "x"}], ["billing", "tech"], max_labels=2, sensitive=False)
    assert "escalate" not in json.dumps(out) and out["failed"] == 1
