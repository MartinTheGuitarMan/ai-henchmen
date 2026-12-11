"""The job file: a small front-matter header and a task prompt. Closed: anything unexpected rejects the job."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
MAX_BYTES = 100_000
SCALARS = {"id", "title", "approved_by", "approved_at", "model", "max_runtime_min", "max_attempts", "network", "workdir"}
LISTS = {"inputs", "done_when", "deliverables"}
REQUIRED = {"id", "title", "approved_by", "approved_at", "model", "max_runtime_min", "workdir", "deliverables"}


class Rejected(Exception):
    """The job may not run; the message says why."""


@dataclass(frozen=True)
class Job:
    id: str
    title: str
    model: str
    max_runtime_min: int
    max_attempts: int
    workdir: str
    inputs: list[str]
    done_when: list[str]
    deliverables: list[str]
    prompt: str


def _value(raw: str) -> str:
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        end = raw.find(raw[0], 1)
        rest = raw[end + 1:].strip()
        if end < 0 or (rest and not rest.startswith("#")):
            raise Rejected("bad quoted value")
        return raw[1:end]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def parse_header(lines: list[str]) -> dict:
    """The YAML subset a job needs: `key: value` and `key:` followed by `- item` lines."""
    out: dict = {}
    key = None
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.fullmatch(r"\s+-\s+(.*)", line)
        if item:
            if key not in LISTS:
                raise Rejected("list item outside a list")
            out[key].append(_value(item.group(1)))
            continue
        pair = re.fullmatch(r"([a-z_]+):(.*)", line)
        if not pair:
            raise Rejected("unreadable header line")
        key, value = pair.group(1), _value(pair.group(2))
        if key not in SCALARS | LISTS:
            raise Rejected(f"unknown key {key}")
        if key in out:
            raise Rejected(f"key {key} given twice")
        if key in LISTS:
            if value:
                raise Rejected(f"{key} must be a list")
            out[key] = []
        else:
            out[key] = value
    return out


def _number(header: dict, key: str, default: int, top: int) -> int:
    raw = header.get(key, str(default))
    if not re.fullmatch(r"\d{1,5}", raw) or not 1 <= int(raw) <= top:
        raise Rejected(f"{key} must be 1-{top}")
    return int(raw)


def load(path: Path, approver: str) -> Job:
    try:
        if path.is_symlink() or path.stat().st_size > MAX_BYTES:
            raise Rejected("job file is a link or too large")
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise Rejected("job file cannot be read") from e
    if not lines or lines[0].strip() != "---":
        raise Rejected("no header")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise Rejected("header not closed") from None
    header = parse_header(lines[1:end])
    if header.get("approved_by") != approver:
        raise Rejected("not approved")
    missing = sorted(k for k in REQUIRED if not header.get(k))
    if missing:
        raise Rejected(f"missing: {', '.join(missing)}")
    try:
        datetime.fromisoformat(header["approved_at"])
    except ValueError:
        raise Rejected("approved_at is not a date and time") from None
    if not ID_RE.fullmatch(header["id"]):
        raise Rejected("bad id")
    if header.get("network", "false") != "false":
        raise Rejected("network jobs are not supported yet")
    for name in header["deliverables"]:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*/?", name) or name.rstrip("/") in ("status.json", "log", "job.md"):
            raise Rejected("bad deliverable name")
    if all(n.endswith("/") for n in header["deliverables"]):
        raise Rejected("at least one deliverable must be a file")
    prompt = "\n".join(lines[end + 1:]).strip()
    if not prompt:
        raise Rejected("empty task")
    return Job(id=header["id"], title=header["title"], model=header["model"],
               max_runtime_min=_number(header, "max_runtime_min", 60, 600),
               max_attempts=_number(header, "max_attempts", 1, 5), workdir=header["workdir"],
               inputs=header.get("inputs", []), done_when=header.get("done_when", []),
               deliverables=header["deliverables"], prompt=prompt)
