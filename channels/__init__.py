"""Messaging channels. Slack is adapter #1 (its receive side is still bolt in bot.py; sending goes through here);
other platforms (WhatsApp, ...) are adapters in this package, off unless configured in .env.

Conv ids: Slack keeps its bare form (C123, C123/1796141145.438979). Other platforms are "<prefix>:<native id>"
(wa:+4915123456789), so one send(conv, ...) routes by prefix, from the bot, the MCP tools and the CLIs alike.
"""

import re

from common import PLATFORM_CONV, journal

from .base import Channel, Msg

__all__ = ["Channel", "Msg", "is_foreign", "is_platform_user", "get", "enabled_channels", "send"]

_factories: dict[str, str] = {"wa": "channels.whatsapp:WhatsApp"}
_instances: dict[str, Channel | None] = {}
USER_KEY = re.compile(r"[a-z]{2,10}:[^\s/]+")  # wa:+4915..., the user= value of a non-Slack header


def is_foreign(conv: str) -> bool:
    return bool(conv) and PLATFORM_CONV.fullmatch(conv) is not None


def is_platform_user(user: str) -> bool:
    return USER_KEY.fullmatch(user) is not None


def get(prefix: str) -> Channel | None:
    """The adapter for a conv prefix, built lazily from the environment; None when it isn't configured."""
    if prefix not in _instances:
        target = _factories.get(prefix)
        if not target:
            _instances[prefix] = None
        else:
            import importlib
            mod, _, cls = target.partition(":")
            c = getattr(importlib.import_module(mod), cls)()
            _instances[prefix] = c if c.enabled() else None
    return _instances[prefix]


def enabled_channels() -> list[Channel]:
    return [c for p in _factories if (c := get(p))]


def send(conv: str, text: str = "", files: list[str] | None = None) -> str:
    ch = get(conv.partition(":")[0])
    if ch is None:
        raise ValueError(f"no channel is configured for {conv!r} (its env vars are not set)")
    return ch.post(conv, text, files)
