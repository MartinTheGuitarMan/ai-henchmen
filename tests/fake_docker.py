#!/usr/bin/env python3
"""Stand-in for the docker CLI (tests never call the real one). Called as `python fake_docker.py STATE docker-args...`
through a small shell shim, because the sandbox gives docker almost no environment. STATE is a JSON file:
{"images": [...] or "*", "run_mode": "exec"|"hang"|"error", "calls": [{"argv", "env", "tar"?}]}.
`run` with run_mode exec runs the container's command on the host with cwd = the --mount source (fake only)."""
import io
import json
import os
import subprocess
import sys
import tarfile
import time

path, argv = sys.argv[1], sys.argv[2:]
st = json.load(open(path))
call = {"argv": argv, "env": dict(os.environ)}
if argv[:1] == ["--context"]:
    argv = argv[2:]


def save():
    st["calls"].append(call)
    json.dump(st, open(path, "w"))


if argv[:2] == ["image", "inspect"]:
    save()
    sys.exit(0 if st["images"] == "*" or argv[-1] in st["images"] else 1)
if argv[:1] == ["build"]:
    data = sys.stdin.buffer.read()
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        call["tar"] = {m.name: t.extractfile(m).read().decode(errors="replace") for m in t.getmembers() if m.isfile()}
    tag = argv[argv.index("-t") + 1]
    if st["images"] != "*":
        st["images"].append(tag)
    save()
    sys.exit(0)
if argv[:1] in (["kill"], ["rm"], ["pull"]):
    save()
    sys.exit(0)
if argv[:1] == ["version"]:
    save()
    print("27.0.0")
    sys.exit(0)
if argv[:2] == ["image", "ls"]:
    save()
    print("\n".join([] if st["images"] == "*" else st["images"]))
    sys.exit(0)
if argv[:1] == ["run"]:
    save()
    mode = st.get("run_mode", "exec")
    if mode == "hang":
        time.sleep(30)
    if mode == "echo":
        print(st.get("stdout", ""))
        sys.exit(st.get("rc", 0))
    if mode == "error":
        print("docker: no such image", file=sys.stderr)
        sys.exit(125)
    with_value = {"--name", "--network", "--tmpfs", "--cpus", "--memory", "--memory-swap", "--pids-limit", "--ulimit",
                  "--user", "--cap-drop", "--security-opt", "-e", "--mount", "-w", "--pull"}
    i, src = 1, None
    while argv[i].startswith("-"):
        if argv[i] == "--mount":
            src = dict(kv.split("=", 1) for kv in argv[i + 1].split(","))["source"]
        i += 2 if argv[i] in with_value else 1
    cmd = argv[i + 1:]
    if cmd and cmd[0] in ("python", "python3"):
        cmd = [sys.executable, *cmd[1:]]
    p = subprocess.run(cmd, cwd=src, env={"PATH": "/usr/bin:/bin"})
    sys.exit(p.returncode)
save()
sys.exit("unsupported " + " ".join(argv))
