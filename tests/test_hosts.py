from __future__ import annotations

import copy
from datetime import time

import pytest

from minions.errors import BadConfig, HandoffRefused
from orchestra import handoff as H
from orchestra import hosts

CFG = {
    "hosts": {
        "host-a": {"reach": "local", "memory_gb": 24, "sandbox": False, "lanes": {
            "lane-a": {"parallel": 2, "runner": ["worker-run"], "allows": ["low", "personal"],
                       "windows": {"day": {"window": "07:00-22:00", "parallel": 1},
                                   "night": {"window": "22:00-07:00", "parallel": 3}},
                       "priority_holder": {"lane": "lane-b", "cap": 1}}}},
        "host-b": {"reach": "ssh:host-b", "memory_gb": 32, "sandbox": True, "lanes": {
            "lane-b": {"parallel": 1, "runner": ["worker-run", "--fast"], "models": ["small-coder"]}}},
    }
}


def lanes():
    return hosts.parse_hosts(copy.deepcopy(CFG))


def test_parse_ok():
    ls = lanes()
    assert ls["lane-b"]["ssh"] == "host-b" and ls["lane-a"]["ssh"] is None
    assert ls["lane-b"]["allows"] == ["low"]          # fail closed by default
    assert len(hosts.check_report(ls)) == 2


def mutate(fn):
    c = copy.deepcopy(CFG)
    fn(c)
    return c


@pytest.mark.parametrize("fn", [
    lambda c: c["hosts"]["host-b"].update(reach="ssh:bad alias"),
    lambda c: c["hosts"]["host-b"].update(reach="ssh:-oProxyCommand=x"),
    lambda c: c["hosts"]["host-b"].update(reach="ssh:a;b"),
    lambda c: c["hosts"]["host-b"].update(reach="rsh:x"),
    lambda c: c["hosts"]["host-b"]["lanes"]["lane-b"].update(parallel=0),
    lambda c: c["hosts"]["host-b"]["lanes"]["lane-b"].update(parallel=True),
    lambda c: c["hosts"]["host-b"]["lanes"]["lane-b"].update(runner=["a b"]),
    lambda c: c["hosts"]["host-b"]["lanes"]["lane-b"].update(runner=["x;rm"]),
    lambda c: c["hosts"]["host-b"]["lanes"]["lane-b"].update(runner=[]),
    lambda c: c["hosts"]["host-b"]["lanes"]["lane-b"].update(extra=1),
    lambda c: c["hosts"]["host-b"]["lanes"]["lane-b"].update(allows=["public"]),
    lambda c: c["hosts"]["host-a"]["lanes"]["lane-a"].update(priority_holder={"lane": "nope", "cap": 1}),
    lambda c: c["hosts"]["host-a"]["lanes"]["lane-a"].update(priority_holder={"lane": "lane-a", "cap": 1}),
    lambda c: c["hosts"]["host-a"]["lanes"]["lane-a"]["windows"]["day"].update(window="7-22"),
    lambda c: c["hosts"]["host-a"]["lanes"]["lane-a"]["windows"].update(dusk={"window": "01:00-02:00", "parallel": 1}),
    lambda c: c["hosts"]["host-a"]["lanes"].update({"lane-b": CFG["hosts"]["host-b"]["lanes"]["lane-b"]}),
    lambda c: c["hosts"]["host-a"].update(sandbox="yes"),
    lambda c: c.update(hosts={}),
])
def test_config_rejections(fn):
    with pytest.raises(BadConfig):
        hosts.parse_hosts(mutate(fn))


def test_windows_day_night_and_wrap():
    ln = lanes()["lane-a"]
    assert hosts.effective_parallel(ln, time(12, 0))[0] == 1
    assert hosts.effective_parallel(ln, time(23, 30))[0] == 3
    assert hosts.effective_parallel(ln, time(3, 0))[0] == 3


def test_priority_holder_caps_lane():
    ln = lanes()["lane-a"]
    assert hosts.effective_parallel(ln, time(23, 0), holder_running=0)[0] == 3
    n, why = hosts.effective_parallel(ln, time(23, 0), holder_running=2)
    assert n == 1 and any("capped" in w for w in why)


def job(i, lane="lane-a", **kw):
    return H.validate_handoff({"id": i, "goal": "g", "inputs": [], "done_when": ["x"], "authority": 0, "lane": lane,
                               "results_to": f"r/{i}.json", "privacy_class": "low", "submitted_by": "s", **kw})


def test_plan_lane_parallelism_and_after():
    ls = lanes()
    out = hosts.plan(ls, [job("j1"), job("j2"), job("j3", lane="lane-b"), job("j4", lane="lane-b", after=["j3"])],
                     time(12, 0))
    v = {o["id"]: o["verdict"] for o in out}
    assert v == {"j1": "runs now", "j2": "waits", "j3": "runs now", "j4": "waits"}
    assert "slot(s) of the lane are taken" in " ".join(out[1]["why"])
    assert any("after j3" in w for w in out[3]["why"])
    night = hosts.plan(ls, [job("j1"), job("j2")], time(23, 0))
    assert [o["verdict"] for o in night] == ["runs now", "runs now"]
    capped = hosts.plan(ls, [job("j1"), job("j2")], time(23, 0), active={"lane-b": 1})
    assert [o["verdict"] for o in capped] == ["runs now", "waits"]


def test_plan_refusals():
    ls = lanes()
    out = hosts.plan(ls, [job("j1", lane="lane-zzz"), job("j2", lane="lane-b", privacy_class="personal"),
                          job("j3", lane="lane-a", needs={"sandbox": True}),
                          job("j4", lane="lane-b", needs={"model": "other"}),
                          job("j5", lane="lane-a", needs={"mem_gb": 99})], time(12, 0))
    assert [o["verdict"] for o in out] == ["refused"] * 5
    with pytest.raises(HandoffRefused):
        hosts.check_fit(ls["lane-b"], job("j6", lane="lane-b", privacy_class="restricted"))
