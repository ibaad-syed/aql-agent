"""Shared by the worker/schedule tools: call the bot's local control API with this process's AGENT_TOKEN."""

import json
import os
import sys
import urllib.request


def request(cmd: str, args: dict) -> tuple[bool, str]:
    url, token = os.environ.get("AGENT_API"), os.environ.get("AGENT_TOKEN")
    if not url or not token:
        return False, "only works inside the bot's brain or workers (AGENT_API / AGENT_TOKEN not set)"
    req = urllib.request.Request(url, data=json.dumps({"token": token, "cmd": cmd, "args": args}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            out = json.loads(r.read())
    except Exception as e:
        return False, f"error: the bot's control API is unreachable ({e})"
    return out["ok"], out["text"]


def call(cmd: str, args: dict) -> None:
    ok, text = request(cmd, args)
    print(text)
    sys.exit(0 if ok else 1)


def take(args: list[str], flag: str, has_value: bool = True):
    """Pop `--flag value` (or a bare `--flag` when has_value is False) from args."""
    if flag not in args:
        return None if has_value else False
    i = args.index(flag)
    if not has_value:
        args.pop(i)
        return True
    if i + 1 >= len(args):
        sys.exit(f"{flag} needs a value")
    value = args[i + 1]
    del args[i : i + 2]
    return value
