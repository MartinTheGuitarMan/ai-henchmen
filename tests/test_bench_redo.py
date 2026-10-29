"""bench/run.py: --redo reruns only the (model, tool) units asked for and keeps the other results."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from minions.config import Config

RUN = Path(__file__).resolve().parent.parent / "bench" / "run.py"


def load_run():
    spec = importlib.util.spec_from_file_location("bench_run", RUN)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bench_run"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_redo_with_tools_keeps_the_other_units(tmp_path, monkeypatch):
    run = load_run()
    cfg = Config(name="m", backend="lmstudio", base_url="http://example.invalid/v1", model="x", cloud=True, key_env="K")
    old = {"status": "done", "items": [{"ok": True}]}
    (tmp_path / "m.json").write_text(json.dumps({"model": "m", "units": {"same": old, "tag_batch": old, "ask": old}}))
    ran = []
    monkeypatch.setattr(run, "run_unit", lambda roster, sens, t: ran.append(t) or {"status": "done", "items": [{"ok": False}]})
    run.work_machine([cfg], "local", tmp_path, ["tag_batch", "ask"], True, 0)
    units = json.loads((tmp_path / "m.json").read_text())["units"]
    assert sorted(ran) == ["ask", "tag_batch"]
    assert units["same"] == old                                   # not asked for: kept
    assert units["tag_batch"]["items"] == [{"ok": False}] and units["ask"]["items"] == [{"ok": False}]


def test_without_redo_done_units_are_skipped(tmp_path, monkeypatch):
    run = load_run()
    cfg = Config(name="m", backend="lmstudio", base_url="http://example.invalid/v1", model="x", cloud=True, key_env="K")
    done = {"status": "done", "items": []}
    (tmp_path / "m.json").write_text(json.dumps({"model": "m", "units": {"ask": done}}))
    ran = []
    monkeypatch.setattr(run, "run_unit", lambda roster, sens, t: ran.append(t) or {"status": "done", "items": []})
    run.work_machine([cfg], "local", tmp_path, ["ask", "tag_batch"], False, 0)
    assert ran == ["tag_batch"]
