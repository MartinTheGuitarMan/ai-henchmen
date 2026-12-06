"""Fake docker, colima and vm_stat for sandbox and worker tests (never the real tools). Each fake is a tiny shell shim
in a temp bin dir that calls the Python fake with its state file, because the sandbox gives these tools only PATH and
HOME (so FAKE_* environment variables would never reach them)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE = 16384


def _shim(path: Path, script: str, state: Path) -> str:
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / script}" "{state}" "$@"\n')
    path.chmod(0o755)
    return str(path)


def vm_stat_text(free_gb: float) -> str:
    pages = int(free_gb * 1024 ** 3 / PAGE)
    return (f"Mach Virtual Memory Statistics: (page size of {PAGE} bytes)\nPages free:{pages:>30}.\n"
            "Pages active:                             1000.\nPages inactive:                              0.\n"
            "Pages speculative:                           0.\nPages wired down:                         500.\n")


class Fakes:
    def __init__(self, tmp: Path, images="*", running=None, free_gb: float = 16.0):
        self.bin = tmp / "fakebin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.docker_state = tmp / "docker-state.json"
        self.colima_state = tmp / "colima-state.json"
        self.vm_file = tmp / "vm_stat.txt"
        self.docker_state.write_text(json.dumps({"images": images, "run_mode": "exec", "calls": []}))
        self.colima_state.write_text(json.dumps({"running": running or {}, "fail_start": False, "calls": []}))
        self.set_free(free_gb)
        vm = self.bin / "vm_stat"
        vm.write_text(f'#!/bin/sh\nexec /bin/cat "{self.vm_file}"\n')
        vm.chmod(0o755)
        self.table = {"colima_bin": _shim(self.bin / "colima", "fake_colima.py", self.colima_state),
                      "docker_bin": _shim(self.bin / "docker", "fake_docker.py", self.docker_state),
                      "vm_stat_bin": str(vm), "state_dir": str((tmp / "sbx-state").resolve()),
                      "gate_wait_s": 0, "gate_poll_s": 1, "test_timeout_s": 20}

    def set_free(self, gb: float) -> None:
        self.vm_file.write_text(vm_stat_text(gb))

    def docker(self) -> dict:
        return json.loads(self.docker_state.read_text())

    def set_docker(self, **kw) -> None:
        d = self.docker()
        d.update(kw)
        self.docker_state.write_text(json.dumps(d))

    def colima(self) -> dict:
        return json.loads(self.colima_state.read_text())

    def set_colima(self, **kw) -> None:
        d = self.colima()
        d.update(kw)
        self.colima_state.write_text(json.dumps(d))

    def runs(self) -> list:
        return [c for c in self.docker()["calls"] if c["argv"][2:3] == ["run"]]
