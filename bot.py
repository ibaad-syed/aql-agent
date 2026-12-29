"""One Claude across Slack, running on a small always-on computer (a Raspberry Pi).

Every DM, group DM and channel thread the bot is part of streams into a single long-lived Claude session (the brain,
see agent.py). The brain answers quick things itself and hands real work to background Claude workers that post
their own progress and results; it can message, inspect and stop them mid-task, and run scheduled jobs.
Uses the Slack app's bot token (xoxb-) by default, or a user token (xoxp-) to answer as a person's account.
"""

import json
import logging
import os
import re
import signal
import sys
import threading
import time
import urllib.request
from pathlib import Path

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

import channels
import shadow
from agent import Api, Brain, Convs, Scheduler, Slack, Workers
from channels.router import Router
from common import (BOT_NAME, IS_BOT_TOKEN, LOCAL_BRAIN_MODEL, ADMINS, ALLOWED_BOTS, ADMINS_FILE, ALLOWED, APP_TOKEN, FILES_DIR, OTHERS_PERMISSION_MODE, OWNERS, PERMISSION_MODE,
                    USER_TOKEN, WORK_DIR, JsonState, SlackNames, conv_id, journal)

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

if not ALLOWED:
    raise SystemExit("ALLOWED_USER_IDS is empty — refusing to start (anyone could run commands on this machine).")

app = App(token=USER_TOKEN)
_auth = app.client.auth_test()
TEAM_ID, SELF_ID = _auth["team_id"], _auth["user_id"]

names = SlackNames(app.client)
slack = Slack(app.client)
convs = Convs()
brain = Brain(slack)
workers = Workers(slack, brain, convs, names)
scheduler = Scheduler(workers, brain)
api = Api(brain, workers, scheduler, convs)

seen = JsonState("seen", {"keys": []})  # recent channel:ts handled (Slack redelivers events after reconnects)
seen_set = set(seen.data["keys"])
alive = JsonState("alive", {"ts": None})
STOP_WORDS = {"stop", "stop it", "cancel", "nvm stop", "stop all", "abort"}


def first_seen(key: str) -> bool:
    with seen.lock:
        if key in seen_set:
            return False
        seen_set.add(key)
        seen.data["keys"] = (seen.data["keys"] + [key])[-3000:]
        seen.save()
        return True


router = Router(brain, convs, workers, first_seen)


def start_channels() -> None:
    """Other messaging platforms (WhatsApp, ...): each starts only when its env vars are set."""
    for ch in channels.enabled_channels():
        try:
            ch.start(lambda m, ch=ch: router.handle(ch, m))
        except Exception as e:  # a broken adapter must never take Slack down
            print(f"[{ch.name}] failed to start: {e!r}")


def handle_admin_command(channel: str, thread_ts: str | None, text: str) -> bool:
    """`grant @user`, `revoke @user`, `admins`, `use opus|sonnet|haiku|local`, `which brain?`. True if it was a command."""
    m = re.fullmatch(r"\s*(grant|revoke)\s+((?:<@[A-Z0-9]+(?:\|[^>]*)?>[\s,]*)+)", text, re.I)
    if m:
        action, targets = m.group(1).lower(), re.findall(r"<@([A-Z0-9]+)", m.group(2))
        notes = []
        for t in targets:
            if action == "grant":
                ADMINS.add(t)
                notes.append(f"<@{t}> now has full access")
            elif t in OWNERS:
                notes.append(f"<@{t}> is an owner (set in .env) and can't be revoked here")
            else:
                ADMINS.discard(t)
                notes.append(f"<@{t}> is back to read-only")
        ADMINS_FILE.write_text(json.dumps(sorted(ADMINS - OWNERS), indent=2))
        print(f"Admin command: {action} {targets}")
    elif m := re.fullmatch(r"\s*(?:use|switch to|brain)\s+(opus|sonnet|haiku|local)\s*(?:brain)?[.!]?\s*", text, re.I):
        model = m.group(1).lower()
        if model == brain.model():
            notes = [f"already on {model}"]
        else:
            old = brain.set_model(model)
            notes = [f"brain switched {old} -> {model}. fresh session; memory and journal carry over."]
            if model == "local":
                notes.append(f":warning: local = {LOCAL_BRAIN_MODEL} on the pi's cpu, no claude. measured: one shell-tool reply took "
                             "~15 min (first word after ~11 min). shell only, no slack tools, far weaker judgement. `use opus` switches back.")
        print(f"Admin command: brain {model}")
    elif re.fullmatch(r"\s*(?:which|what)\s+brain\??\s*", text, re.I):
        model = brain.model()
        notes = [f"brain: {model}" + (f" ({LOCAL_BRAIN_MODEL} via ollama)" if model == "local" else " (claude, via the token)")]
    elif text.strip().lower() == "admins":
        notes = [f"<@{u}>{' (owner)' if u in OWNERS else ''}" for u in sorted(ADMINS)]
    else:
        return False
    app.client.chat_postMessage(channel=channel, thread_ts=thread_ts, text="\n".join(notes))
    return True


def download_files(files: list[dict]) -> list[str]:
    """Save Slack attachments locally so Claude can Read them (images included). Needs the files:read scope."""
    FILES_DIR.mkdir(exist_ok=True)
    paths = []
    for f in files:
        url = f.get("url_private_download") or f.get("url_private")
        if not url:
            continue
        dest = FILES_DIR / f"{f.get('id', 'file')}-{Path(f.get('name') or 'file').name}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {USER_TOKEN}"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            if "text/html" in resp.headers.get("Content-Type", ""):  # Slack serves a login page when the token lacks files:read
                raise PermissionError("Slack refused the download (missing files:read scope?)")
            dest.write_bytes(resp.read())
        paths.append(str(dest))
    return paths


def recent_context(channel: str, thread_ts: str | None, before_ts: str) -> str:
    """The conversation so far, for the first message the brain sees from a conversation."""
    try:
        if thread_ts:
            msgs = app.client.conversations_replies(channel=channel, ts=thread_ts, limit=200)["messages"]
        else:
            msgs = list(reversed(app.client.conversations_history(channel=channel, limit=15)["messages"]))
    except Exception as e:
        print(f"Could not read conversation {channel}/{thread_ts}: {e}")
        return ""
    lines = [f"  {'you' if m.get('user') == SELF_ID else names.user(m.get('user', ''))}: {m.get('text', '')[:800]}"
             for m in msgs if float(m["ts"]) < float(before_ts) and m.get("text") and m.get("subtype") in (None, "file_share")][-15:]
    return ("(first message you see from this conversation; earlier messages, oldest first:)\n" + "\n".join(lines) + "\n") if lines else ""


def in_thread(channel: str, thread_ts: str) -> bool:
    """True if the account started, was mentioned in, or replied in this thread."""
    if convs.known(conv_id(channel, thread_ts)):
        return True
    try:
        messages = app.client.conversations_replies(channel=channel, ts=thread_ts, limit=200)["messages"]
    except Exception as e:
        print(f"Could not read thread {channel}/{thread_ts}: {e}")
        return False
    return any(m.get("user") == SELF_ID or f"<@{SELF_ID}" in m.get("text", "") for m in messages)


def process(event: dict, offline: bool = False) -> None:
    """One Slack message: filter, then hand it to the brain with a header saying where it came from."""
    channel_type = event.get("channel_type")
    if channel_type not in ("im", "mpim", "channel", "group") or event.get("subtype") not in (None, "file_share", "bot_message"):
        return
    channel, thread_ts, user = event["channel"], event.get("thread_ts"), event.get("user", "")
    text = event.get("text", "")
    if user != SELF_ID and (event.get("subtype") == "bot_message" or (event.get("bot_id") and user not in ALLOWED_BOTS)):
        return  # other agents only when listed
    if user == SELF_ID:  # our own posts (brain, workers): remember them so the brain doesn't double-post
        brain.note_post(conv_id(channel, thread_ts))
        if not offline and not IS_BOT_TOKEN:  # (a bot token's posts are journaled when sent)
            journal(f"[{names.conversation(channel)} {conv_id(channel, thread_ts)}] you: {text}")
        return
    if not first_seen(f"{channel}:{event['ts']}"):
        return
    mentioned = re.search(rf"<@{SELF_ID}(?:\|[^>]*)?>", text) is not None
    # Channels: a top-level post needs an @-mention and is answered in a thread on it; after that, every message
    # in a thread the account is part of is heard, like a person following the thread.
    if channel_type in ("channel", "group"):
        if not thread_ts:
            if not mentioned:
                return
            thread_ts = event["ts"]
        elif not mentioned and not in_thread(channel, thread_ts):
            return
    elif channel_type == "mpim" and not thread_ts:
        thread_ts = event["ts"]  # group DMs: every message is heard, but a top-level one is answered in a thread under it
    team = event.get("user_team") or event.get("team")
    if team and team != TEAM_ID:
        print(f"Ignored message from {user} in external team {team}")
        return
    if "*" not in ALLOWED and user not in ALLOWED:
        print(f"Ignored message from {user} (not in ALLOWED_USER_IDS)")
        return
    if user in ADMINS and handle_admin_command(channel, thread_ts, text):
        return
    files = event.get("files") or []
    clean = re.sub(rf"<@{SELF_ID}(?:\|[^>]*)?>", f"@{BOT_NAME}", text).strip()
    if not clean and not files:
        return
    conv = conv_id(channel, thread_ts)
    group = channel_type != "im"
    print(f"Message from {user} in {conv}{' (offline)' if offline else ''}: {clean[:200]}")
    if not offline and (not group or mentioned):  # 👀 = "seen", only in 1:1 DMs or when @-mentioned
        try:
            app.client.reactions_add(channel=channel, timestamp=event["ts"], name="eyes")
        except Exception as e:
            if "already_reacted" not in str(e):
                print(f"Could not react to {channel}/{event['ts']}: {e}")

    where = names.conversation(channel) + (" thread" if thread_ts and channel_type != "im" else "")
    new_conv = convs.heard(conv, user, event["ts"], channel_type, where)
    access = "admin" if user in ADMINS else "read-only"
    when = time.strftime("%H:%M", time.localtime(float(event["ts"])))
    header = (f"[slack conv={conv} | {where} | from {names.user(user)} ({access}) | {when}"
              f"{' | sent while you were offline' if offline else ''}{' | @-mentions you' if mentioned else ''}]")
    body = clean
    if files:
        try:
            paths = download_files(files)
            body += "\n(attached files, use Read to view: " + ", ".join(paths) + ")"
        except Exception as e:
            body += f"\n(they attached {len(files)} file(s) but downloading failed: {e})"
    # A thread this message starts has no earlier replies: show the chat around it instead.
    ctx_thread = thread_ts if channel_type != "im" and thread_ts != event["ts"] else None
    context = recent_context(channel, ctx_thread, event["ts"]) if new_conv else ""

    note = ""
    if clean.lower().strip(" .!") in STOP_WORDS:
        stopped = workers.stop_conv(conv)
        note = f"\n[system: they said stop; interrupted workers in this conv: {', '.join(stopped) or 'none were running'}]"
    journal(f"[{where} {conv}] {names.user(user)}: {clean}" + (f" (+{len(files)} file(s))" if files else ""))
    if shadow.enabled():  # shadow mode: a local model's reply-or-skip guess, logged only (never affects the reply)
        try:
            plain = lambda n: re.sub(r"\s*<@\w+>", "", n)
            shadow.observe(conv, "dm" if channel_type == "im" else "thread" if thread_ts and thread_ts != event["ts"] else "channel",
                           "admin" if user in ADMINS else "peer bot" if user in ALLOWED_BOTS else "other", clean,
                           plain(where), plain(names.user(user)), mentioned,
                           any(m != SELF_ID for m in re.findall(r"<@(\w+)", text)))
        except Exception as e:  # never let the shadow break a reply
            print(f"[shadow] skipped: {e!r}")
    brain.deliver(f"{header}\n{context}{body}{note}", conv, human=True)


@app.event("message")
def on_message(event, client):
    try:
        process(event)
    except Exception as e:
        print(f"Failed to handle message {event.get('channel')}/{event.get('ts')}: {e!r}")


_channel_types: dict[str, str] = {}


def channel_type_of(channel: str) -> str:
    """app_mention events carry no channel_type: work it out (D = 1:1 DM; else ask Slack once and cache)."""
    if channel.startswith("D"):
        return "im"
    if channel not in _channel_types:
        c = app.client.conversations_info(channel=channel)["channel"]
        _channel_types[channel] = ("mpim" if c.get("is_mpim") else "im" if c.get("is_im")
                                   else "group" if c.get("is_private") else "channel")
    return _channel_types[channel]


@app.event("app_mention")
def on_mention(event, client):
    """An @-mention. Slack sends it even when the app has no message.* event for that kind of conversation (a group
    DM without message.mpim, a channel without message.channels), so it is the one way in there. When the matching
    message event also arrives, first_seen drops the second copy."""
    try:
        process({**event, "channel_type": event.get("channel_type") or channel_type_of(event["channel"])})
    except Exception as e:
        print(f"Failed to handle mention {event.get('channel')}/{event.get('ts')}: {e!r}")


def catch_up(since: float | None) -> None:
    """Hand the brain messages that arrived while the bot was down (DMs, group DMs, and threads it was in)."""
    if not since:
        return
    since = max(since, time.time() - 24 * 3600)
    found = 0
    try:
        cursor = None
        while True:
            r = app.client.users_conversations(types="im,mpim", limit=200, cursor=cursor, exclude_archived=True)
            for c in r["channels"]:
                if c.get("updated") and c["updated"] / (1000 if c["updated"] > 1e11 else 1) < since:
                    continue
                kind = "im" if c.get("is_im") else "mpim"
                for m in reversed(app.client.conversations_history(channel=c["id"], oldest=str(since), limit=50)["messages"]):
                    process({**m, "channel": c["id"], "channel_type": kind}, offline=True)
                    found += 1
            cursor = r.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                break
        for conv, c in list(convs.state.data.items()):
            if "/" in conv and c["kind"] in ("channel", "group", "mpim") and c.get("last", 0) > time.time() - 7 * 86400:
                channel, thread = conv.split("/")
                for m in app.client.conversations_replies(channel=channel, ts=thread, oldest=str(since), limit=100)["messages"]:
                    if float(m["ts"]) > since and m["ts"] != thread:
                        process({**m, "channel": channel, "channel_type": c["kind"]}, offline=True)
                        found += 1
    except Exception as e:
        print(f"Catch-up failed: {e!r}")
    print(f"Catch-up: checked messages since {time.strftime('%H:%M:%S', time.localtime(since))} ({found} seen)")


def heartbeat() -> None:
    while True:
        alive.data["ts"] = time.time()
        alive.save()
        time.sleep(20)


def shutdown(*_):
    print("Shutting down: stopping brain and workers (workers resume on next start)")
    brain.shutdown()
    workers.shutdown()
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(f"{BOT_NAME} (one brain + workers) as {SELF_ID} in {WORK_DIR} (team {TEAM_ID}); allowed: {', '.join(sorted(ALLOWED))}; "
          f"admins ({PERMISSION_MODE}): {', '.join(sorted(ADMINS)) or 'none'}; others: {OTHERS_PERMISSION_MODE}")
    api.serve()
    start_channels()
    workers.recover()
    handler = SocketModeHandler(app, APP_TOKEN)
    handler.connect()
    threading.Thread(target=catch_up, args=(alive.data.get("ts"),), name="catch-up", daemon=True).start()
    threading.Thread(target=heartbeat, name="heartbeat", daemon=True).start()
    threading.Event().wait()
