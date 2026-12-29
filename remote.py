"""Workers on other computers: the same `claude -p` stream-json session as a local worker, run over ssh.

A local worker is `claude -p --input-format stream-json ...` with its stdin/stdout piped to the bot. A remote worker
is that same command run through `ssh <machine> "cd <dir> && exec claude -p ..."`: ssh carries the pipe, so the
bot reads turns, answers and tool calls exactly as for a local one, and messages sent mid-task still arrive.

- The machines are listed in machines.json next to this file (untracked; see machines.example.json). Each needs
  ssh key access from this computer (BatchMode, no passwords) and its own signed-in Claude Code.
- The worker has no MCP tools there (the bot's tools live here). For progress posts it gets `aql-say`, a small
  script that calls this bot's control API through a reverse tunnel ssh opens for that worker (-R port). The final
  answer needs nothing: it comes back over the pipe and the bot posts it as usual.
- Its system prompt and env (API address, its token) go into files under ~/.aql-worker/<name>/ (mode 600), not
  onto the command line, so they don't show in `ps` there.
- Sign-in: over ssh a Mac's claude can't read its keychain login ("Not logged in"), so by default (auth "token") the
  bot sends its own long-lived Claude token as the first line on the pipe; the remote shell reads it into
  CLAUDE_CODE_OAUTH_TOKEN and execs claude. It is never written to disk or put on a command line there.
  auth "own" uses that computer's own login instead (a Linux box signed in with a token of its own).
- Stopping kills the local ssh and, to be sure, the claude process there (found by its session id).
"""

import json
import os
import random
import re
import shlex
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
MACHINES_FILE = HERE / "machines.json"
REMOTE_ROOT = ".aql-worker"  # under the remote home
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]


class RemoteError(RuntimeError):
    pass


def machines() -> dict[str, dict]:
    """{name: {ssh, dir?, claude?, path?, note?}} from machines.json; {} when there is none."""
    try:
        data = json.loads(MACHINES_FILE.read_text())
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[remote] machines.json unreadable: {e!r}")
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and v.get("ssh") and not k.startswith("_")}


def machine(name: str) -> dict:
    m = machines().get(name)
    if not m:
        known = ", ".join(machines()) or "none (machines.json is empty or missing)"
        raise RemoteError(f"unknown machine {name!r}; known: {known}")
    return m


def describe() -> str:
    """One line per machine for the prompts (empty string when there are none). "workers": false marks one that is
    reachable by plain ssh only (e.g. Windows, whose ssh shell is cmd.exe, not the POSIX shell workers need)."""
    return "\n".join(f"  - {n} ({m['ssh']}): {m.get('note') or ''}"
                     + ("" if m.get("workers", True) else " [ssh only: no workers there]") for n, m in machines().items())


def worker_machine(name: str) -> dict:
    m = machine(name)
    if not m.get("workers", True):
        raise RemoteError(f"{name} is ssh only (no workers there: its shell isn't POSIX); use ssh from a worker here")
    return m


def _path_prefix(m: dict) -> str:
    if not m.get("workers", True):  # not a POSIX shell (Windows cmd.exe): send the command as it is
        return ""
    # a non-login ssh shell often lacks the user's PATH (Homebrew, ~/.local/bin, nvm)
    extra = m.get("path") or "$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
    return f"export PATH={extra}:$PATH; "


def ssh(name: str, cmd: str, stdin: str | None = None, timeout: float = 30) -> str:
    m = machine(name)
    try:
        r = subprocess.run(["ssh", *SSH_OPTS, m["ssh"], _path_prefix(m) + cmd], input=stdin, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RemoteError(f"ssh to {name} timed out after {timeout:.0f}s")
    if r.returncode != 0:
        raise RemoteError((r.stderr or r.stdout).strip()[-400:] or f"ssh to {name}: exit {r.returncode}")
    return r.stdout


def check(name: str) -> str:
    """Can we reach it, and does it have claude? Returns 'ok: <claude version>' or raises."""
    m = machine(name)
    out = ssh(name, f"{m.get('claude') or 'claude'} --version", timeout=20).strip()
    return f"ok: {out}"


def put(name: str, path: str, content: str, mode: str = "600") -> None:
    q = shlex.quote(path)
    ssh(name, f"mkdir -p \"$(dirname {q})\" && umask 077 && cat > {q} && chmod {mode} {q}", stdin=content)


SAY = r'''#!/usr/bin/env python3
"""Post a progress message to this worker's Slack conversation (remote workers of the bot).

  aql-say "message"    (Slack mrkdwn; files can't be uploaded from here: say where they are, or copy them back)
"""
import json, os, sys, urllib.request
text = " ".join(sys.argv[1:]).strip()
if not text or text in ("-h", "--help"):
    sys.exit(__doc__)
url, token = os.environ.get("AGENT_API"), os.environ.get("AGENT_TOKEN")
if not url or not token:
    sys.exit("aql-say only works inside a remote worker (AGENT_API / AGENT_TOKEN not set)")
req = urllib.request.Request(url, data=json.dumps({"token": token, "cmd": "slack.say", "args": {"text": text}}).encode(),
                             headers={"Content-Type": "application/json"})
try:
    out = json.loads(urllib.request.urlopen(req, timeout=30).read())
except Exception as e:
    sys.exit(f"the bot is unreachable ({e}); the tunnel closes when the worker's ssh ends")
print(out["text"])
sys.exit(0 if out["ok"] else 1)
'''


def prepare(name: str, worker: str, system_prompt: str, env: dict[str, str], api_port: int) -> tuple[list[str], dict]:
    """Write the worker's files there; return (ssh argv prefix up to the remote command, info).
    The caller appends one string: the remote command built by command()."""
    if not re.fullmatch(r"[a-z0-9-]+", worker):
        raise RemoteError(f"bad worker name {worker!r}")
    m = worker_machine(name)
    home = ssh(name, "printf %s \"$HOME\"").strip()
    d = f"{home}/{REMOTE_ROOT}/{worker}"
    port = random.randint(20000, 59999)
    api = f"http://127.0.0.1:{port}/api"
    put(name, f"{home}/{REMOTE_ROOT}/bin/aql-say", SAY, mode="700")
    if m.get("gui"):
        put(name, f"{home}/{REMOTE_ROOT}/bin/aql-gui-run", GUI_RUN, mode="700")
    put(name, f"{d}/system.md", system_prompt)
    put(name, f"{d}/settings.json", json.dumps({"env": {**env, "AGENT_API": api}}))
    argv = ["ssh", *SSH_OPTS, "-T", "-o", "ExitOnForwardFailure=yes",
            "-R", f"127.0.0.1:{port}:127.0.0.1:{api_port}", m["ssh"]]
    wd = m.get("dir") or "~/aql-work"
    workdir = home + wd[1:] if wd.startswith("~") else wd
    return argv, {"home": home, "dir": d, "workdir": workdir, "port": port}


def is_gui(name: str) -> bool:
    """A machine whose workers run in the user's GUI (Aqua) login session through launchd, so Claude Code can use the
    keychain login and the Claude in Chrome extension (--chrome). Over plain ssh a Mac's keychain is locked and a
    long-lived token turns browser control off."""
    return bool(machine(name).get("gui"))


GUI_RUN = r'''#!/bin/sh
# aql-gui-run <worker dir> <workdir> <path> <claude args...>: run claude as a launchd job in the GUI session, with
# its stdin/stdout piped through fifos to this ssh session. Stops the job when ssh ends.
d=$1; wd=$2; pth=$3; shift 3
n=$(basename "$d"); label="ai.aql.w.$n"; u=$(id -u)
io="$d/io"; rm -rf "$io"; mkdir -p "$io"; mkfifo "$io/in" "$io/out"
{ echo '#!/bin/sh'; echo "export PATH=$pth:\$PATH"; echo "cd $wd || exit 1"
  printf 'exec'; for a in "$@"; do printf " '%s'" "$(printf %s "$a" | sed "s/'/'\\\\''/g")"; done
  echo " <'$io/in' >'$io/out' 2>'$io/err'"; } > "$io/run.sh"
chmod 700 "$io/run.sh"
cat > "$io/job.plist" <<EOP
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>Label</key><string>$label</string><key>ProgramArguments</key><array><string>$io/run.sh</string></array><key>RunAtLoad</key><true/></dict></plist>
EOP
cleanup() { launchctl bootout "gui/$u/$label" >/dev/null 2>&1; rm -rf "$io"; }
trap cleanup EXIT HUP TERM INT
launchctl bootout "gui/$u/$label" >/dev/null 2>&1
launchctl bootstrap "gui/$u" "$io/job.plist" || exit 1
cat "$io/out" &
r=$!
cat <&0 > "$io/in"  # stdin ends when the bot's ssh ends: give claude a moment to finish, then stop the job
for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 $r 2>/dev/null || break; sleep 1; done
[ -s "$io/err" ] && tail -c 2000 "$io/err" >&2
exit 0
'''


def wants_token(name: str) -> bool:
    return (machine(name).get("auth") or "token") == "token"


def command(name: str, info: dict, claude_args: list[str]) -> str:
    """The remote shell command: cd to the work dir and exec claude with our flags (system prompt and env from files)."""
    m = machine(name)
    claude = m.get("claude") or "claude"
    args = [*claude_args, "--append-system-prompt-file", f"{info['dir']}/system.md", "--settings", f"{info['dir']}/settings.json"]
    wd = shlex.quote(info["workdir"])
    if is_gui(name):  # launchd job in the GUI session; fifos carry the stream-json pipe (see GUI_RUN)
        extra = m.get("path") or "$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
        pth = f"{extra}:{info['home']}/{REMOTE_ROOT}/bin:/usr/bin:/bin"
        return (_path_prefix(m) + f"exec sh {shlex.quote(info['home'] + '/' + REMOTE_ROOT + '/bin/aql-gui-run')} "
                f"{shlex.quote(info['dir'])} {wd} {shlex.quote(pth)} {claude} " + " ".join(shlex.quote(a) for a in args))
    auth = "IFS= read -r CLAUDE_CODE_OAUTH_TOKEN; export CLAUDE_CODE_OAUTH_TOKEN; " if wants_token(name) else ""
    return (_path_prefix(m) + auth + f"export PATH={shlex.quote(info['home'] + '/' + REMOTE_ROOT + '/bin')}:$PATH; "
            f"mkdir -p {wd} && cd {wd} && exec {claude} " + " ".join(shlex.quote(a) for a in args))


def kill_session(name: str, session_id: str) -> None:
    # only a full session id: a short pattern would match every claude on that computer
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", session_id or ""):
        raise RemoteError(f"refusing to pkill with session id {session_id!r}")
    # [c]laude: the regex can't match this ssh command's own shell, which holds the pattern text (it killed itself)
    ssh(name, f"pkill -TERM -f {shlex.quote('[c]laude.*' + session_id)} || true", timeout=15)
