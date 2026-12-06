from __future__ import annotations

import copy

import pytest

from minions.errors import HandoffInvalid, HandoffRefused, ResultRejected
from orchestra import handoff as H

BASE = {"id": "job-1", "goal": "Summarise the notes", "inputs": ["notes/a.txt"], "done_when": ["summary file exists"],
        "authority": 1, "lane": "lane-a", "results_to": "results/job-1.json", "privacy_class": "low",
        "submitted_by": "session-x"}
CODE = {**BASE, "id": "job-2", "authority": 2, "branch": "lane-a/fix-parser",
        "repo": "/srv/repos/parser", "test_command": ["python", "-m", "pytest", "-q"],
        "needs": {"model": "small-coder", "mem_gb": 8, "sandbox": True}, "after": ["job-1"]}
TLDR = "TLDR: Fixed the parser, because it dropped commas; tests pass."


def ok(**kw):
    return {**BASE, **kw}


def test_valid_defaults_filled():
    h = H.validate_handoff(BASE)
    assert h["needs"] == {} and h["after"] == [] and "branch" not in h


@pytest.mark.parametrize("bad", [
    {"extra": 1}, {"id": "bad id"}, {"goal": "two\nlines"}, {"goal": ""}, {"inputs": "a"}, {"done_when": []},
    {"authority": 4}, {"authority": True}, {"authority": "1"}, {"lane": "Lane A"}, {"results_to": "../x"},
    {"results_to": "a b"}, {"privacy_class": "public"}, {"submitted_by": "a b"}, {"needs": {"gpu": 1}},
    {"needs": {"sandbox": "yes"}}, {"needs": {"mem_gb": -1}}, {"after": ["job-9", "job-9"]}, {"after": ["job-1"]},
    {"after": "job-0"}, {"branch": "lane-a/x"},
])
def test_schema_rejections(bad):
    with pytest.raises(HandoffInvalid):
        H.validate_handoff(ok(**bad))


def test_missing_key():
    h = dict(BASE)
    del h["goal"]
    with pytest.raises(HandoffInvalid):
        H.validate_handoff(h)


def test_authority_3_refused():
    with pytest.raises(HandoffRefused) as e:
        H.validate_handoff(ok(authority=3))
    assert e.value.code == "MINION_HANDOFF_REFUSED"


@pytest.mark.parametrize("branch", [None, "fix", "main", "other/fix", "lane-a/", "lane-a/../x", "lane-a/Bad Name",
                                    "lane-a/x.lock", "lane-a/-x"])
def test_branch_rule(branch):
    h = {**CODE}
    if branch is None:
        del h["branch"]
    else:
        h["branch"] = branch
    with pytest.raises(HandoffInvalid):
        H.validate_handoff(h)


@pytest.mark.parametrize("kw", [
    {"repo": None}, {"test_command": None}, {"repo": "relative/dir"}, {"repo": "/srv/../etc"}, {"repo": "/srv/a b"},
    {"repo": 3}, {"test_command": []}, {"test_command": "pytest -q"}, {"test_command": ["pytest", "-q; rm"]},
    {"test_command": ["pytest", ""]}, {"test_command": ["a:b"]}, {"test_command": ["x"] * 21},
])
def test_repo_and_test_command_rules(kw):
    h = {**CODE}
    for k, v in kw.items():
        if v is None:
            del h[k]
        else:
            h[k] = v
    with pytest.raises(HandoffInvalid):
        H.validate_handoff(h)


def test_repo_ok_below_authority_2_but_test_command_is_not():
    h = H.validate_handoff(ok(repo="/srv/repos/notes"))
    assert h["repo"] == "/srv/repos/notes" and "test_command" not in h
    with pytest.raises(HandoffInvalid):
        H.validate_handoff(ok(repo="/srv/repos/notes", test_command=["pytest"]))


def test_code_handoff_ok():
    assert H.validate_handoff(CODE)["branch"] == "lane-a/fix-parser"


def result(**kw):
    r = {"id": "job-2", "status": "done", "summary_tldr": TLDR, "artifacts": ["patch.diff"], "branch": "lane-a/fix-parser",
         "diff_stat": {"files": 2, "insertions": 10, "deletions": 3},
         "tests": {"command": "python -m pytest -q", "passed": 12, "failed": 0}}
    r.update(kw)
    return {k: v for k, v in r.items() if v is not None}


def test_result_ok():
    c = H.validate_handoff(CODE)
    assert H.validate_result(result(), c)["status"] == "done"


@pytest.mark.parametrize("kw", [
    {"tests": None}, {"diff_stat": None}, {"branch": None}, {"branch": "lane-a/other"},
    {"diff_stat": {"files": 0, "insertions": 0, "deletions": 0}},
    {"tests": {"command": "pytest", "passed": 0, "failed": 0}},
    {"tests": {"command": "pytest", "passed": 3, "failed": 1}},
    {"summary_tldr": "Fixed the parser."}, {"summary_tldr": "TLDR: Fixed it.\nTLDR: x, because y; z."},
    {"status": "ok"}, {"id": "other"}, {"extra": 1}, {"artifacts": "x"},
])
def test_code_result_rejections(kw):
    c = H.validate_handoff(CODE)
    with pytest.raises(ResultRejected) as e:
        H.validate_result(result(**kw), c)
    assert e.value.code == "MINION_RESULT_REJECTED"


def test_failed_code_result_needs_no_tests():
    c = H.validate_handoff(CODE)
    r = result(status="failed", tests=None, diff_stat=None, branch=None)
    assert H.validate_result(r, c)["status"] == "failed"


def test_noncode_job_cannot_carry_code_fields():
    h = H.validate_handoff(BASE)
    r = {"id": "job-1", "status": "done", "summary_tldr": TLDR, "artifacts": []}
    assert H.validate_result(r, h)
    with pytest.raises(ResultRejected):
        H.validate_result({**r, "tests": {"command": "x", "passed": 1, "failed": 0}}, h)


def test_enforce_ladder_rechecks_validated_forms():
    c = H.validate_handoff(CODE)
    assert H.enforce_ladder(c) is c
    with pytest.raises(HandoffRefused):
        H.enforce_ladder({**c, "authority": 3})
    with pytest.raises(HandoffInvalid):
        H.enforce_ladder({**c, "branch": "main"})
    with pytest.raises(HandoffInvalid):
        H.enforce_ladder({**H.validate_handoff(BASE), "branch": "lane-a/x"})


def test_failed_result_helper_is_valid():
    h = H.validate_handoff(copy.deepcopy(CODE))
    assert H.validate_result(H.failed_result(h, "the worker wrote no result"), h)["status"] == "failed"
