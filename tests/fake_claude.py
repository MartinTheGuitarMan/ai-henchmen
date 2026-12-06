#!/usr/bin/env python3
"""Stand-in for the claude binary. Behaviour picked by FAKE_CLAUDE_MODE; argv, cwd and stdin go to FAKE_ARGV_OUT."""
import json, os, sys, time
mode = os.environ.get("FAKE_CLAUDE_MODE", "answer")
prompt = sys.stdin.read()
if os.environ.get("FAKE_ARGV_OUT"):
    open(os.environ["FAKE_ARGV_OUT"], "w").write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt,
                                                          "token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")}))
tldr = os.environ.get("FAKE_TLDR", "")


def reply(text, is_error=False):
    print(json.dumps({"type": "result", "result": text, "is_error": is_error}))
    sys.exit(0)


if mode == "hang":
    time.sleep(60)
if mode == "badjson":
    print("this is not json"); sys.exit(0)
if mode == "fail":
    reply("something went wrong", True)
if mode == "answer":
    reply("The answer is 42." + ("\n" + tldr if tldr else ""))
if mode == "empty":
    reply("   ")
if mode in ("edit", "noedit"):
    if mode == "edit":
        open("data.txt", "w").write(os.environ.get("FAKE_CONTENT", "ok\n"))
        open(".env.local", "w").write("SECRET=1\n")
    reply("Edited data.txt." + ("\n" + tldr if tldr else ""))
