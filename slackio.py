"""Posting to and reading Slack as the bot account; shared by the MCP tools and the slack-say / slack-read CLIs."""

import os
import time
from pathlib import Path

from slack_sdk import WebClient

import channels
from common import IS_BOT_TOKEN, USER_TOKEN, journal, parse_conv, to_mrkdwn

_client: WebClient | None = None


def client() -> WebClient:
    global _client
    if _client is None:
        _client = WebClient(token=USER_TOKEN)
    return _client


def post(conv: str, text: str = "", files: list[str] | None = None) -> str:
    if channels.is_foreign(conv):  # wa:... etc: route to that platform's adapter
        return channels.send(conv, text, files)
    channel, thread = parse_conv(conv)
    if fake := os.environ.get("AGENT_FAKE_SLACK"):  # tests: write posts to a file instead of Slack
        with open(fake, "a") as f:
            f.write(f"{time.strftime('%H:%M:%S')} MCP-SAY {conv} :: {text} {files or ''}\n")
        return f"posted to {conv}"
    c = client()
    text = to_mrkdwn(text.strip()) if text else ""
    if IS_BOT_TOKEN:
        journal(f"[{conv}] you: {text}" + (f" (+{len(files)} file(s))" if files else ""))
    if files:
        missing = [f for f in files if not Path(f).is_file()]
        if missing:
            raise FileNotFoundError(f"no such file: {', '.join(missing)}")
        uploads = [{"file": f, "filename": Path(f).name} for f in files]
        c.files_upload_v2(channel=channel, thread_ts=thread, file_uploads=uploads, initial_comment=text or None)
    elif text:
        ts = c.chat_postMessage(channel=channel, thread_ts=thread, text=text).get("ts")
        if not thread and ts:  # a new top-level post: give back its thread's conv id for follow-ups and workers
            return f"posted to {conv}; its thread is conv={channel}/{ts}"
    else:
        raise ValueError("nothing to post (give text and/or files)")
    return f"posted to {conv}"


def read(conv: str, limit: int = 30) -> str:
    if channels.is_foreign(conv):
        return "(reading history is not supported on this channel; only messages that reach you are visible)"
    channel, thread = parse_conv(conv)
    c = client()
    if thread:
        msgs = c.conversations_replies(channel=channel, ts=thread, limit=200)["messages"][-limit:]
    else:
        msgs = list(reversed(c.conversations_history(channel=channel, limit=limit)["messages"]))
    names: dict[str, str] = {}
    lines = []
    for m in msgs:
        u = m.get("user", "")
        if u and u not in names:
            try:
                info = c.users_info(user=u)["user"]
                names[u] = f"{info.get('real_name') or info.get('name') or u} <@{u}>"
            except Exception:
                names[u] = f"<@{u}>"
        when = time.strftime("%b %d %H:%M", time.localtime(float(m["ts"])))
        replies = f" [{m['reply_count']} replies: conv {channel}/{m['ts']}]" if m.get("reply_count") and not thread else ""
        files = " [files: " + ", ".join(f.get("name", "?") for f in m.get("files", [])) + "]" if m.get("files") else ""
        lines.append(f"{when} {names.get(u, m.get('username') or 'bot')}: {m.get('text', '')}{files}{replies}")
    return "\n".join(lines) or "(no messages)"
