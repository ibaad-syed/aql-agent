"""MCP server ("bot") giving the brain and workers typed tools for Slack, workers and schedules.

The brain has no shell at all, so these are its only way to act: no quoting problems and no way to smuggle a
command into an argument. Each brain/worker process gets its own instance with its AGENT_TOKEN, so the bot knows
who is calling and what that caller is allowed to do.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))

from mcp.server.mcpserver import MCPServer  # noqa: E402

import slackio  # noqa: E402
from _api import request  # noqa: E402
from common import conv_id  # noqa: E402

server = MCPServer("bot", instructions=f"Slack, workers and schedules for {os.environ.get('BOT_NAME', 'the bot')}.")
WORKER_NAME = os.environ.get("WORKER_NAME", "")
OWN_CONV = conv_id(os.environ["SLACK_CHANNEL"], os.environ.get("SLACK_THREAD_TS") or None) if os.environ.get("SLACK_CHANNEL") else None


def api(cmd: str, **args) -> str:
    ok, text = request(cmd, args)
    if not ok:
        raise RuntimeError(text)
    return text


@server.tool()
def slack_say(text: str = "", conv: str | None = None, files: list[str] | None = None) -> str:
    """Post a message (Slack mrkdwn) and/or upload files (absolute paths: screenshots, clips, logs) to a conversation.
    conv is the conv= id from a message header (C123 or C123/1796141145.438979 for a thread); workers may omit it to
    post into their own conversation."""
    target = conv or OWN_CONV
    if not target:
        raise ValueError("pass conv (the conv= id of the conversation to post in)")
    if WORKER_NAME and text.strip():  # tag worker progress posts so parallel tasks in one thread are tellable apart
        text = f"`{WORKER_NAME}` {text}"
    return slackio.post(target, text, files)


@server.tool()
def slack_read(conv: str, limit: int = 30) -> str:
    """Read the most recent messages of a conversation or thread the account can see (oldest first)."""
    return slackio.read(conv, limit)


@server.tool()
def worker_start(conv: str, for_user: str, name: str, task: str, quiet: bool = False, continue_from: str | None = None,
                 max_minutes: int | None = None, machine: str | None = None) -> str:
    """Start a background worker: a full Claude Code session (shell, code, git/PRs) that posts its progress and final
    answer into conv. task must contain everything it needs (who asked, what, context, links).
    for_user is the Slack user id of the person who asked; it decides permissions (admins' workers can act,
    everyone else's are read-only). quiet: only post if there's something worth reporting. continue_from: name of a
    previous worker whose session (all its context) this one continues. Only a few run at once (MAX_WORKERS; RAM).
    max_minutes: stop it after this many minutes of one stretch of work (default 360); you hear when it hits the
    cap, and worker_send resumes it. Set it lower for small checks, higher for known long builds.
    machine: run it on another computer (a name from machines(); admins only), over ssh, with that computer's own
    shell, files and Claude login; it doesn't count against this machine's worker cap. Omit to run here."""
    return api("worker.start", conv=conv, **{"for": for_user}, name=name, task=task, quiet=quiet, continue_of=continue_from,
               max_minutes=max_minutes, machine=machine)


@server.tool()
def machines() -> str:
    """Other computers workers can run on (worker_start machine=...), from machines.json."""
    return api("machines")


@server.tool()
def worker_list(include_old: bool = False) -> str:
    """Running and recent workers: status, conversation, who it's for, task, latest activity."""
    return api("worker.list", all=include_old)


@server.tool()
def worker_show(name: str) -> str:
    """A worker's status, recent activity (tool calls) and last answer."""
    return api("worker.show", name=name)


@server.tool()
def worker_send(name: str, message: str) -> str:
    """Send a follow-up or correction to a worker. A running worker sees it at its next step (no restart); a finished or
    stopped one resumes with its full context; that resumed turn's final text comes back to you, not to Slack
    (the worker can still slack_say)."""
    return api("worker.send", name=name, text=message)


@server.tool()
def worker_stop(name: str) -> str:
    """Stop a worker now, including commands it started. It keeps its context; worker_send resumes it."""
    return api("worker.stop", name=name)


@server.tool()
def schedule_add(conv: str, for_user: str, name: str, when: str, task: str, quiet: bool = False,
                 command: str | None = None, timeout: int = 300) -> str:
    """Schedule a task: each run starts a worker with it, posting into conv. when: a 5-field cron expression in the
    machine's local time ("0 9 * * 1-5" = weekdays 9:00), "every 30m" / "every 6h" / "every 1d", or
    "once 2026-12-02 15:00". quiet: post only when there's something worth reporting (good for monitors).
    for_user: the Slack user id of the person who asked (decides permissions).
    command (script mode, admins only): a shell command run from the bot repo instead of a worker (no Claude, so no
    cost), killed after timeout seconds. Its stdout is posted to conv as is (print nothing when all is well); lines
    starting "BRAIN:" come to you instead, with task, so a check that finds work hands it to you. A non-zero exit is
    logged; 3 in a row come to you. Use it when a run is just "run this script" or a cheap check before real work."""
    return api("schedule.add", conv=conv, **{"for": for_user}, name=name, when=when, task=task, quiet=quiet,
               command=command, timeout=timeout)


@server.tool()
def schedule_list() -> str:
    """All scheduled jobs with their next run."""
    return api("schedule.list")


@server.tool()
def schedule_update(id: str, action: str, command: str | None = None, timeout: int | None = None) -> str:
    """Change a scheduled job: action is "run" (now), "pause", "resume", "remove", or "command": set its command and/or
    timeout (script mode, see schedule_add; admins only), or command "" to make it a worker job again."""
    if action not in ("run", "pause", "resume", "remove", "command"):
        raise ValueError('action must be "run", "pause", "resume", "remove" or "command"')
    if action == "command":
        if command is None:
            raise ValueError('pass command (or "" to go back to a worker)')
        return api("schedule.command", id=id, command=command, timeout=timeout)
    return api(f"schedule.{action}", id=id)


if __name__ == "__main__":
    server.run("stdio")
