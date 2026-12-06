#!/usr/bin/env python3
"""Stand-in for colima (tests never call the real one). `python fake_colima.py STATE args...` through a shell shim.
STATE: {"running": {profile: bool}, "fail_start": bool, "calls": [argv...]}. Supports status/start/stop --profile P."""
import json
import sys

path, argv = sys.argv[1], sys.argv[2:]
st = json.load(open(path))
st["calls"].append(argv)
p = argv[argv.index("--profile") + 1]
rc = 0
if argv[0] == "status":
    rc = 0 if st["running"].get(p) else 1
elif argv[0] == "start":
    if st.get("fail_start"):
        rc = 1
    else:
        st["running"][p] = True
elif argv[0] == "stop":
    st["running"][p] = False
else:
    rc = 2
json.dump(st, open(path, "w"))
sys.exit(rc)
