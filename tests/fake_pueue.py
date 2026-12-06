#!/usr/bin/env python3
"""Stand-in for the pueue binary (tests never call the real one). State lives in the JSON file FAKE_PUEUE_STATE;
every call's argv is appended to state["calls"]. Tests change task statuses by editing the file.
Supported: group add, parallel -g G N, add -g G -l L --print-task-id [--after IDS...] -- CMD..., status --json."""
import json
import os
import sys

path = os.environ["FAKE_PUEUE_STATE"]
try:
    st = json.load(open(path))
except OSError:
    st = {"next": 0, "tasks": {}, "groups": {"default": {"status": "Running", "parallel_tasks": 1}}, "calls": []}
argv = sys.argv[1:]
st["calls"].append(argv)
if argv[:1] == ["-c"]:
    cfg, argv = argv[1], argv[2:]
    st["calls"][-1] = {"config": cfg, "argv": argv}
else:
    st["calls"][-1] = {"config": None, "argv": argv}


def save():
    json.dump(st, open(path, "w"))


if os.environ.get("FAKE_PUEUE_FAIL") == argv[0]:
    print("fake failure", file=sys.stderr)
    save()
    sys.exit(1)
if argv[:2] == ["group", "add"]:
    st["groups"][argv[2]] = {"status": "Running", "parallel_tasks": 1}
elif argv[0] == "parallel":
    assert argv[1] == "-g"
    st["groups"][argv[2]]["parallel_tasks"] = int(argv[3])
elif argv[0] == "add":
    rest = argv[1:]
    sep = rest.index("--")
    opts, cmd = rest[:sep], rest[sep + 1:]
    group, label, after, i = "default", "", [], 0
    while i < len(opts):
        o = opts[i]
        if o == "-g":
            group, i = opts[i + 1], i + 2
        elif o == "-l":
            label, i = opts[i + 1], i + 2
        elif o == "--print-task-id":
            i += 1
        elif o == "--after":
            i += 1
            while i < len(opts) and not opts[i].startswith("-"):
                after.append(int(opts[i]))
                i += 1
        else:
            sys.exit("unknown option " + o)
    tid = st["next"]
    st["next"] += 1
    st["tasks"][str(tid)] = {"id": tid, "group": group, "label": label, "dependencies": after, "command": " ".join(cmd),
                             "argv": cmd, "status": {"Queued": {"enqueued_at": "2026-01-01T00:00:00Z"}}}
    print(tid)
elif argv[:2] == ["status", "--json"]:
    print(json.dumps({"tasks": st["tasks"], "groups": st["groups"]}))
else:
    save()
    sys.exit("unsupported " + " ".join(argv))
save()
