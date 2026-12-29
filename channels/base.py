"""The adapter interface and the normalised incoming message."""

import time
from dataclasses import dataclass, field
from pathlib import Path

from common import chunks, journal


@dataclass
class Msg:
    """One incoming message, whatever the platform."""
    channel: str            # adapter name: "whatsapp"
    conv: str               # conv id the brain replies to: "wa:+4915..."
    user: str               # platform user key: "wa:+4915..."
    text: str = ""
    ts: float = field(default_factory=time.time)
    msg_id: str = ""        # platform message id (dedup, read receipts)
    name: str = ""          # display name the platform gave, if any
    media: list[dict] = field(default_factory=list)  # opaque per-adapter attachment descriptors
    group: bool = False
    mentioned: bool = False


class Channel:
    """One messaging platform. Subclasses implement send_text/send_file (+ optionally the rest)."""
    name = ""               # "whatsapp"
    prefix = ""             # conv prefix: "wa"
    max_len = 3500          # chars per message
    admin_capable = True    # False: never grants admin (set per platform if it can't tie a sender to a person)

    def enabled(self) -> bool:
        return False

    def fmt(self, text: str) -> str:
        """Convert the brain's GitHub-style markdown to this platform's."""
        return text

    def send_text(self, conv: str, text: str) -> None:
        raise NotImplementedError

    def send_file(self, conv: str, path: str, caption: str = "") -> None:
        raise NotImplementedError

    def mark_seen(self, msg: Msg) -> None:
        """Read receipt / typing indicator (the Slack 👀). Optional."""

    def download(self, msg: Msg) -> list[str]:
        """Save attachments under files/ and return the paths. Optional."""
        return []

    def display_name(self, user: str) -> str:
        return user

    def start(self, on_message) -> None:
        """Start the inbound transport (a thread); call on_message(Msg) for each message. Optional."""

    def post(self, conv: str, text: str = "", files: list[str] | None = None) -> str:
        """Send text and/or files to conv: format, chunk, journal. The one entry point the rest of the bot uses."""
        text = self.fmt(text.strip()) if text else ""
        files = files or []
        if not text and not files:
            raise ValueError("nothing to post (give text and/or files)")
        missing = [f for f in files if not Path(f).is_file()]
        if missing:
            raise FileNotFoundError(f"no such file: {', '.join(missing)}")
        journal(f"[{conv}] you: {text}" + (f" (+{len(files)} file(s))" if files else ""))
        if files:
            for i, f in enumerate(files):
                self.send_file(conv, f, text if i == 0 and len(text) <= 1000 else "")
            if len(text) > 1000:
                for part in chunks(text, self.max_len):
                    self.send_text(conv, part)
        else:
            for part in chunks(text, self.max_len):
                self.send_text(conv, part)
        return f"posted to {conv}"
