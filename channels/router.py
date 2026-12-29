"""Incoming messages from non-Slack channels: dedup, identity, permissions, header, then the brain.
The Slack path (bot.py process) is unchanged; this is the same job for adapters that give a normalised Msg."""

import os
import re
import time
from collections import defaultdict, deque

import shadow
from common import ADMINS, ALLOWED, STATE_DIR, journal

from . import identities
from .base import Channel, Msg

STOP_WORDS = {"stop", "stop it", "cancel", "nvm stop", "stop all", "abort"}
# Unknown senders (not in identities.json): "readonly" = the brain answers them read-only (like a Slack stranger who is
# allowed in), "ignore" = silently dropped. Per-sender cap per hour so a stranger can't burn tokens.
UNKNOWN = os.environ.get("UNKNOWN_SENDERS", "readonly")
UNKNOWN_PER_HOUR = int(os.environ.get("UNKNOWN_SENDER_MAX_PER_HOUR", "20") or 20)


class Router:
    def __init__(self, brain, convs, workers, first_seen):
        self.brain, self.convs, self.workers, self.first_seen = brain, convs, workers, first_seen
        self._hits: dict[str, deque] = defaultdict(deque)

    def _over_limit(self, user: str) -> bool:
        q, now = self._hits[user], time.time()
        while q and q[0] < now - 3600:
            q.popleft()
        if len(q) >= UNKNOWN_PER_HOUR:
            return True
        q.append(now)
        return False

    def handle(self, ch: Channel, msg: Msg, offline: bool = False) -> None:
        if msg.msg_id and not self.first_seen(f"{ch.prefix}:{msg.msg_id}"):
            return
        user, person = identities.resolve(msg.user)
        known = person is not None
        if not known:
            if UNKNOWN == "ignore":
                print(f"Ignored message from unknown {msg.user} on {ch.name}")
                return
            if self._over_limit(user):
                print(f"Rate-limited unknown {msg.user} on {ch.name}")
                return
        elif "*" not in ALLOWED and user.startswith(("U", "W")) and user not in ALLOWED and user not in ADMINS:
            print(f"Ignored message from {user} ({msg.user}; not in ALLOWED_USER_IDS)")
            return
        # no admin commands (grant/use opus/...) from here: those stay Slack-only, so a chat number can't mint admins
        access = "admin" if user in ADMINS else "read-only"
        text = msg.text.strip()
        if not text and not msg.media:
            return
        print(f"Message from {user} ({msg.user}) in {msg.conv}{' (offline)' if offline else ''}: {text[:200]}")
        if not offline:
            try:
                ch.mark_seen(msg)
            except Exception as e:
                print(f"Could not mark seen {msg.conv}/{msg.msg_id}: {e}")
        who = person or msg.name or msg.user
        where = f"{ch.name} DM" if not msg.group else f"{ch.name} group"
        new_conv = self.convs.heard(msg.conv, user, str(msg.ts), "im" if not msg.group else "mpim", where)
        header = (f"[{ch.name} conv={msg.conv} | {where} | from {who} ({access}) | user={user} | "
                  f"{time.strftime('%H:%M', time.localtime(msg.ts))}"
                  f"{' | sent while you were offline' if offline else ''}{'' if known else ' | unknown number'}]")
        body = text
        if msg.media:
            try:
                paths = ch.download(msg)
                body += "\n(attached files, use Read to view: " + ", ".join(paths) + ")"
            except Exception as e:
                body += f"\n(they attached {len(msg.media)} file(s) but downloading failed: {e})"
        note = ""
        if text.lower().strip(" .!") in STOP_WORDS:
            stopped = self.workers.stop_conv(msg.conv)
            note = f"\n[system: they said stop; interrupted workers in this conv: {', '.join(stopped) or 'none were running'}]"
        context = "(first message you see from this conversation)\n" if new_conv else ""
        journal(f"[{where} {msg.conv}] {who}: {text}" + (f" (+{len(msg.media)} file(s))" if msg.media else ""))
        if shadow.enabled():
            try:
                shadow.observe(msg.conv, "dm", "admin" if user in ADMINS else "other", text, where, who, True, False)
            except Exception as e:
                print(f"[shadow] skipped: {e!r}")
        self.brain.deliver(f"{header}\n{context}{body}{note}", msg.conv, human=True)
