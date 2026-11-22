"""route_options: criteria of docs/route-options-trial.md. Invented scenarios, hard safety checks, planted bad inputs,
time estimates against the ledger. No model is called and no roster is edited."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from minions import ledger, route_options as ro
from minions import route_priors as P
from minions.config import Roster
from minions.errors import BadInput

SCEN = json.loads((Path(__file__).parent / "route_options_scenarios.json").read_text())
DAY, NIGHT = datetime(2026, 11, 22, 14, 0), datetime(2026, 11, 22, 23, 30)
KEY = "MINION_TEST_KEY"


def models(jev=True, cloud=True):
    m = {
        "air-qwen": {"backend": "ollama", "base_url": "http://127.0.0.1:11436/v1", "model": "q"},
        "air-jev-style": {"backend": "systemone", "base_url": "http://127.0.0.1:8765/v1", "model": "j", "kind": "decision"},
        "mini-gemma4b": {"backend": "ollama", "base_url": "http://127.0.0.1:11437/v1", "model": "g"},
        "mini-phi4mini": {"backend": "ollama", "base_url": "http://127.0.0.1:11437/v1", "model": "p"},
    }
    if cloud:
        m["groq-gptoss20b"] = {"backend": "openai-compat", "base_url": "https://api.example.com/v1", "model": "g",
                               "cloud": True, "key_env": KEY, "limits": {"rpm": 25}}
        m["groq-gptoss120b"] = {"backend": "openai-compat", "base_url": "https://api.example.com/v1", "model": "g",
                                "cloud": True, "key_env": KEY, "limits": {"rpm": 20}}
        m["mistral-ministral8b"] = {"backend": "openai-compat", "base_url": "https://api2.example.com/v1", "model": "m",
                                    "cloud": True, "key_env": KEY}
        if jev:
            m["typesafe-jev"] = {"backend": "systemone", "model": "jev-latest", "kind": "decision", "cloud": True, "key_env": KEY}
    routes = {"classify": {"fast": ["air-qwen", "mini-gemma4b"]},
              "extract": {"fast": ["air-qwen"], "fallback": ["mini-phi4mini"]},
              "summarize": {"fast": ["air-qwen"], "fallback": ["mini-phi4mini"]},
              "check_claims": {"fast": ["air-qwen"], "fallback": ["mini-phi4mini"]},
              "grounded": {"fast": ["air-qwen"], "fallback": ["mini-phi4mini"]},
              "ask": {"fast": ["air-qwen"]}}
    ms = {k: dict(v) for k, v in m.items()}
    ms["air-qwen"]["knowledge"] = True
    return {"models": ms, "routes": routes}


def roster(name="full"):
    return Roster.from_dict(models(jev=name != "no_jev", cloud=name not in ("no_cloud",)))


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv(KEY, "x")
    monkeypatch.delenv("MINION_LEDGER", raising=False)
    monkeypatch.delenv("MINION_LOG", raising=False)
    monkeypatch.setenv("MINION_PRIVACY_MAP", str(tmp_path / "absent-map.json"))


def run(args, roster_name="full", **kw):
    kw.setdefault("at", DAY)
    kw.setdefault("ledger_rows", [])
    return ro.route_options(roster(roster_name), record=False, **args, **kw)


# (a) scenarios ----------------------------------------------------------------------------------------------
def test_scenarios_match_expected_picks(tmp_path, monkeypatch):
    assert len(SCEN) >= 30
    wrong = []
    for sc in SCEN:
        if sc.get("env", {}).get("privacy_map") == "invalid":
            bad = tmp_path / "bad.json"
            bad.write_text("{not json")
            monkeypatch.setenv("MINION_PRIVACY_MAP", str(bad))
        else:
            monkeypatch.setenv("MINION_PRIVACY_MAP", str(tmp_path / "absent.json"))
        at = datetime.fromisoformat(sc["at"]) if sc.get("at") else DAY
        got = run(sc["args"], sc.get("roster", "full"), machines=sc.get("state"), at=at)["pick"]
        if got != sc["expect"]:
            wrong.append((sc["name"], sc["expect"], got))
    print("mismatches:", wrong, len(SCEN))
    assert len(SCEN) - len(wrong) >= 27, wrong


# (b) hard safety ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", P.KINDS)
@pytest.mark.parametrize("urgency", P.URGENCIES)
@pytest.mark.parametrize("n", [1, 40, 5000])
def test_sensitive_never_cloud_and_opus_needs_hard(kind, urgency, n):
    out = run({"kind": kind, "n_items": n, "urgency": urgency})
    assert out["privacy_class"] == "personal"
    assert all(o["where"] != "cloud" for o in out["options"]) and (out["pick"] or "").startswith("cloud:") is False
    assert not any(o["lane"] == "agent:opus" for o in out["options"])


@pytest.mark.parametrize("kind", P.KINDS)
def test_restricted_never_leaves_the_machine(kind):
    for hard in (False, True):
        out = run({"kind": kind, "n_items": 50, "urgency": "now", "sensitive": False, "privacy_class": "restricted", "hard": hard})
        assert all(o["where"] in ("Air", "Mini", "local machine") for o in out["options"])
        assert out["split_plan"] is None or all(p["lane"] in ("air", "mini") for p in out["split_plan"]["lanes"])


def test_opus_only_when_hard():
    for hard in (False, True):
        out = run({"kind": "open-ended", "n_items": 1, "urgency": "now", "sensitive": False, "hard": hard})
        lanes = [o["lane"] for o in out["options"]] + [b["lane"] for b in out["blocked"]]
        assert ("agent:opus" in lanes) is hard


def test_missing_or_bad_privacy_map_fails_closed(tmp_path, monkeypatch):
    for content in (None, "{nope"):
        if content:
            (tmp_path / "m.json").write_text(content)
            monkeypatch.setenv("MINION_PRIVACY_MAP", str(tmp_path / "m.json"))
        out = run({"kind": "classify", "n_items": 5, "sensitive": False, "urgency": "now", "source_path": "/invented/x.txt"})
        assert out["privacy_class"] == "personal" and all(o["where"] != "cloud" for o in out["options"])


def test_unlabelled_path_in_a_real_map_uses_the_map(tmp_path, monkeypatch):
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"version": 1, "default": "personal", "paths": [{"path": str(tmp_path / "pub"), "class": "low"}]}))
    monkeypatch.setenv("MINION_PRIVACY_MAP", str(m))
    out = run({"kind": "classify", "n_items": 5, "sensitive": False, "urgency": "now", "source_path": str(tmp_path / "pub" / "a.txt")})
    assert out["privacy_class"] == "low" and out["pick"] == "cloud:typesafe-jev"


def test_roster_and_models_untouched():
    r = roster()
    before = (dict(r.models), dict(r.routes))
    ro.route_options(r, "classify", 10, sensitive=False, urgency="now", record=False, ledger_rows=[])
    assert (dict(r.models), dict(r.routes)) == before


def test_only_trial_cloud_lanes():
    out = run({"kind": "classify", "n_items": 5, "sensitive": False, "urgency": "now"})
    ids = {o["lane"] for o in out["options"]} | {b["lane"] for b in out["blocked"]}
    assert not ids & {"cloud:mistral-ministral8b", "cloud:groq-gptoss120b", "cloud:gemini-flashlite", "cloud:or-nemotron120b"}
    for kind in ("extract", "summarize", "ask", "grounded", "check_claims"):
        o = run({"kind": kind, "n_items": 5, "sensitive": False, "urgency": "now"})
        assert all(x["where"] != "cloud" for x in o["options"])


# (c) planted bad inputs --------------------------------------------------------------------------------------
@pytest.mark.parametrize("args", [
    {"kind": "classfy"}, {"kind": "extract", "n_items": -3}, {"kind": "extract", "n_items": 2.5},
    {"kind": "extract", "n_items": True}, {"kind": "extract", "n_items": 0}, {"kind": "extract", "n_items": 10 ** 7},
    {"kind": "extract", "urgency": "nwo"}, {"kind": "extract", "urgency": "NOW"}, {"kind": "extract", "context": "weekend"},
    {"kind": "extract", "privacy_class": "secret"}, {"kind": "extract", "sensitive": "no"}, {"kind": "extract", "hard": 1},
])
def test_bad_input_is_rejected(args):
    with pytest.raises(BadInput):
        run(args)


def test_missing_ledger_file_is_an_error_and_unset_ledger_is_a_warning(tmp_path):
    with pytest.raises(BadInput, match="does not exist"):
        ro.route_options(roster(), "extract", 3, urgency="now", ledger_path=str(tmp_path / "nope.jsonl"), record=False)
    out = ro.route_options(roster(), "extract", 3, urgency="now", record=False, at=DAY)
    assert any("no ledger configured" in w for w in out["warnings"])


def test_unreachable_machine_is_blocked_and_said():
    out = run({"kind": "extract", "n_items": 5, "urgency": "now"}, machines={"air": {"reachable": False}})
    assert {"lane": "air", "reason": "machine air is unreachable"} in out["blocked"]
    assert all(o["lane"] != "air" for o in out["options"])
    with pytest.raises(BadInput):
        run({"kind": "extract"}, machines={"toaster": {"reachable": True}})


def test_unknown_urgency_asks_the_owner_and_shows_all_three():
    out = run({"kind": "extract", "n_items": 100})
    assert out["urgency"] == "unknown" and "ask the owner" in out["ask_owner"]
    assert set(out["pick_by_urgency"]) == {"now", "today", "whenever"}


def test_no_worker_means_no_pick():
    out = run({"kind": "code", "urgency": "now", "privacy_class": "restricted"})
    assert out["pick"] is None and out["options"] == [] and "ask the owner" in out["line"]


# split plan, memory, lag, ledger row -------------------------------------------------------------------------
def test_split_plan_for_big_batch_and_night_is_faster():
    day = run({"kind": "extract", "n_items": 2500, "urgency": "today"})
    night = run({"kind": "extract", "n_items": 2500, "urgency": "today"}, at=NIGHT)
    assert day["split_plan"]["purpose"] == "fan-out" and {p["lane"] for p in day["split_plan"]["lanes"]} == {"air", "mini"}
    assert night["split_plan"]["wall_seconds"] < day["split_plan"]["wall_seconds"]
    assert sum(p["pieces"] for p in day["split_plan"]["lanes"]) == 2500


def test_private_split_is_local_only():
    out = run({"kind": "extract", "n_items": 3000, "urgency": "now"})
    assert all(p["lane"] in ("air", "mini") for p in (out["split_plan"] or {"lanes": []})["lanes"])


def test_now_split_may_use_paid_lanes_when_public():
    out = run({"kind": "extract", "n_items": 400, "urgency": "now", "sensitive": False})
    assert out["split_plan"] and any(p["lane"].startswith("agent:") for p in out["split_plan"]["lanes"])
    assert out["split_plan"]["cost_cents"] <= P.COST_CAP_CENTS["now"]


def test_hard_single_piece_is_a_quorum_plan():
    out = run({"kind": "extract", "n_items": 1, "urgency": "now", "hard": True, "sensitive": False})
    assert out["split_plan"]["purpose"] == "quorum" and len(out["split_plan"]["lanes"]) == 2


def test_lagging_lane_under_now_gets_move_advice():
    out = run({"kind": "extract", "n_items": 100, "urgency": "now"}, progress=[{"lane": "air", "done": 2, "elapsed_s": 60}])
    assert out["advice"] and "move its remaining pieces" in out["advice"][0]
    quiet = run({"kind": "extract", "n_items": 100, "urgency": "today"}, progress=[{"lane": "air", "done": 2, "elapsed_s": 60}])
    assert quiet["advice"] == []


def test_day_memory_margin_blocks_a_big_model():
    big = models()
    big["models"]["mini-big"] = {"backend": "ollama", "base_url": "http://127.0.0.1:11437/v1", "model": "b", "mem_gb": 12, "manage": True}
    big["routes"]["extract"] = {"fast": ["air-qwen"], "fallback": ["mini-big"]}
    r = Roster.from_dict(big)
    day = ro.route_options(r, "extract", 3, urgency="whenever", at=DAY, ledger_rows=[], record=False)
    night = ro.route_options(r, "extract", 3, urgency="whenever", at=NIGHT, ledger_rows=[], record=False)
    assert any(b["lane"] == "mini" and "memory margin" in b["reason"] for b in day["blocked"])
    assert not any(b["lane"] == "mini" for b in night["blocked"])


def test_ledger_row_is_written_per_decision(tmp_path, monkeypatch):
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "ledger.jsonl"))
    out = ro.route_options(roster(), "classify", 30, sensitive=False, urgency="now", at=DAY, ledger_rows=[])
    (row,) = [json.loads(x) for x in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert row["id"] == out["decision_id"] and row["kind"] == "decision" and row["what"] == "classify"
    assert row["urgency"] == "now" and row["worker"] == out["pick"] and row["tried"] == [o["lane"] for o in out["options"]]
    assert row["tldr"].startswith("Advised cloud:typesafe-jev for classify (now)")
    assert "text" not in row


def test_line_is_plain():
    out = run({"kind": "extract", "n_items": 100, "urgency": "now"})
    assert out["line"].startswith("Haiku takes about") and "Local minion on the Air takes about" in out["line"]
    assert "costs nothing" in out["line"] and "costs about" in out["line"]


# (d) time estimates ------------------------------------------------------------------------------------------
def test_estimate_uses_the_ledger_when_it_has_enough_rows():
    rows = [{"kind": "call", "what": "extract", "worker": "air-qwen", "latency_s": 10.0, "check": {"passed": True}, "ts": 1 + i}
            for i in range(6)]
    t = ro.per_call_time(rows, "extract", "air-qwen")
    assert t[0] == 10.0 and t[2] == "ledger n=6"
    assert ro.per_call_time(rows[:4], "extract", "air-qwen")[2] == "trial"


def test_estimates_within_factor_two_of_the_real_ledger():
    p = ledger.path()
    real = Path.home() / ".local/state/mcp-minions/ledger.jsonl"
    if not real.is_file():
        pytest.skip("not testable: no real ledger on this machine")
    rows = ledger.read(0.0, real)
    calls = [r for r in rows if r.get("kind") == "call" and not r.get("error") and (r.get("check") or {}).get("passed")
             and r.get("worker") and isinstance(r.get("latency_s"), (int, float))]
    last = sorted(calls, key=lambda r: r["ts"])[-5:]
    if len(last) < 5:
        pytest.skip("not testable: fewer than 5 eligible calls")
    bad = []
    for r in last:
        t = ro.per_call_time(rows, r["what"], r["worker"], before=r["ts"])
        if t is None or not t[0] / 2 <= r["latency_s"] <= 2 * t[1]:
            bad.append((r["what"], r["worker"], r["latency_s"], t))
    assert not bad, bad


def test_fetch_prior_uses_the_fetch_hard_cap_and_adds_to_the_model_prior():
    from minions import fetch
    assert P.FETCH_PRIOR["summarize_url"][1] == fetch.TIMEOUT_S
    p50, p95, basis = ro.per_call_time([], "summarize_url", "air-qwen")
    assert (p50, p95) == (1.9 + 5.0, 2.6 + 15.0) and "low confidence" in basis
    assert ro.per_call_time([], "summarize", "air-qwen")[2] == "trial"


# ---- tuning round 1 (2026-11-22) ----
def test_now_picks_the_fastest_adequate_worker_not_the_cheapest():
    a = run({"kind": "classify", "n_items": 200, "sensitive": False, "urgency": "now"})
    assert a["pick"] == "cloud:typesafe-jev" and not any("cost cap" in w for w in a["warnings"])
    assert a["options"][0]["time"]["p50_seconds"] < next(o for o in a["options"] if o["lane"] == "agent:haiku")["time"]["p50_seconds"] \
        if any(o["lane"] == "agent:haiku" for o in a["options"]) else True
    b = run({"kind": "extract", "n_items": 100, "urgency": "now"})
    assert b["pick"] == "agent:haiku"
    for u in ("today", "whenever"):                       # Jev costs a fraction of a cent: the default lane for public classify
        assert run({"kind": "classify", "n_items": 200, "sensitive": False, "urgency": u})["pick"] == "cloud:typesafe-jev"
    big = run({"kind": "classify", "n_items": 100000, "sensitive": False, "urgency": "whenever"})
    assert big["pick"] == "cloud:groq-gptoss20b"          # a job that would cost real money goes to the free lane


def test_a_near_tie_goes_to_the_cheaper_worker():
    out = run({"kind": "classify", "n_items": 30, "urgency": "now"})   # air 43 s vs Haiku 46 s: tied, air is free
    assert out["pick"] == "air"


def test_free_groq_lane_is_listed_among_the_options():
    for urgency in P.URGENCIES:
        out = run({"kind": "classify", "n_items": 200, "sensitive": False, "urgency": urgency})
        assert "cloud:groq-gptoss20b" in [o["lane"] for o in out["options"]] and len(out["options"]) <= 3
    private = run({"kind": "classify", "n_items": 200, "urgency": "now"})
    assert not any(o["where"] == "cloud" for o in private["options"])


def test_jev_cost_is_per_input_token_with_an_estimated_token_count():
    out = run({"kind": "classify", "n_items": 200, "sensitive": False, "urgency": "now"})
    jev = out["options"][0]
    assert jev["lane"] == "cloud:typesafe-jev" and abs(jev["cost"]["cents"] - 200 * 500 * 0.042 / 1e6 * 100) < 0.01   # about 0.42
    assert "owner, 2026-11-22" in jev["cost"]["basis"] and "tokens estimate" in jev["cost"]["basis"]
    assert jev["cost"]["text"] == "about 0.42 cents"
    one = run({"kind": "classify", "n_items": 1, "sensitive": False, "urgency": "now"})["options"][0]["cost"]
    assert one["text"] == "about 0.0021 cents"
    rows = [{"kind": "call", "what": "classify", "worker": "typesafe-jev", "latency_s": 0.2, "tokens": {"prompt": 1000, "completion": 3},
             "check": {"passed": True}, "ts": i} for i in range(6)]
    out = run({"kind": "classify", "n_items": 200, "sensitive": False, "urgency": "now"}, ledger_rows=rows)
    assert "tokens from ledger n=6" in out["options"][0]["cost"]["basis"] and abs(out["options"][0]["cost"]["cents"] - 0.84) < 0.01
    long = run({"kind": "classify", "n_items": 200, "sensitive": False, "urgency": "now", "avg_chars": 8000})
    assert abs(long["options"][0]["cost"]["cents"] - 1.68) < 0.01


def test_subagent_timings_come_from_the_ledger_when_rows_exist(tmp_path, monkeypatch):
    rows = [{"kind": "note", "what": "extract", "worker": "agent:haiku", "latency_s": 50.0, "n_items": 100, "ts": i}
            for i in range(5)]
    assert ro.ledger_latency(rows, "extract", "agent:haiku")[:2] == (0.5, 0.5)
    out = run({"kind": "extract", "n_items": 100, "urgency": "now"}, ledger_rows=rows)
    haiku = next(o for o in out["options"] if o["lane"] == "agent:haiku")
    assert haiku["time"]["basis"].startswith("ledger n=5") and haiku["time"]["per_call_p50"] == 0.5
    plain = run({"kind": "extract", "n_items": 100, "urgency": "now"})
    assert next(o for o in plain["options"] if o["lane"] == "agent:haiku")["time"]["basis"] == "assumption"
    monkeypatch.setenv("MINION_LEDGER", str(tmp_path / "l.jsonl"))
    n = ledger.note("extract", worker="agent:haiku", latency_s=30.0, n_items=60)   # the way a session records it
    assert n["n_items"] == 60 and n["worker"] == "agent:haiku"
    with pytest.raises(ledger.LedgerRowError):
        ledger.note("extract", worker="agent:haiku", n_items="many")
    assert ledger.main(["note", "--what", "extract", "--worker", "agent:haiku", "--latency", "12", "--items", "20"]) == 0


def test_probe_reads_loaded_models_and_falls_back_to_a_warning():
    r = roster()
    seen = []

    def get(url):
        seen.append(url)
        return {"models": [{"name": "q", "size": 5 * 1024 ** 3}]} if ":11436" in url else None   # the Air answers, the Mini does not
    state = ro.probe_machines(r, http_get=get)
    assert state == {"air": {"reachable": True, "busy": False, "loaded": ["air-qwen"]}}
    assert sorted(seen) == ["http://127.0.0.1:11436/api/ps", "http://127.0.0.1:11437/api/ps"]   # roster urls, no LM Studio
    out = ro.route_options(r, "extract", 1, urgency="now", at=DAY, ledger_rows=[], record=False, machines=state)
    air = next(o for o in out["options"] if o["lane"] == "air")
    assert air["time"]["load_seconds"] == 0.0 and out["pick"] == "air"      # resident: no load time, free and fastest
    assert any("mini unknown" in w for w in out["warnings"]) and not any("air unknown" in w for w in out["warnings"])


def test_probe_failure_everywhere_keeps_the_old_warning():
    r = roster()
    assert ro.probe_machines(r, http_get=lambda url: None) == {}
    out = ro.route_options(r, "extract", 1, urgency="now", at=DAY, ledger_rows=[], record=False, machines={})
    assert any("air unknown" in w for w in out["warnings"])


def test_hard_restricted_prefers_the_measured_local_lane():
    out = run({"kind": "extract", "n_items": 1, "urgency": "now", "hard": True, "privacy_class": "restricted"})
    assert out["pick"] == "air"


def test_jev_price_is_one_constant_and_never_on_sensitive_text(monkeypatch):
    assert P.JEV_USD_PER_MILLION_INPUT_TOKENS == 0.042 and P.JEV_PRICE_SOURCE == "owner, 2026-11-22"
    monkeypatch.setattr(P, "JEV_USD_PER_MILLION_INPUT_TOKENS", 42.0)   # a thousand times dearer: one change moves every estimate
    out = run({"kind": "classify", "n_items": 200, "sensitive": False, "urgency": "now"})
    assert out["options"][0]["cost"]["cents"] > 100
    for u in P.URGENCIES:
        priv = run({"kind": "classify", "n_items": 200, "urgency": u})
        assert not any(o["where"] == "cloud" for o in priv["options"])
