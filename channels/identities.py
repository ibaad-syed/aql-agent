"""Who is who across platforms. state/identities.json (gitignored) maps people to their platform ids:

  {"alice": ["slack:U0123ABCD", "wa:+4915123456789"], "bob": ["wa:+14155550123"]}

A platform user is resolved to the person's Slack id when they have one (so admin rights, people/<id>/ notes and
worker permissions follow the person), else to their own key ("wa:+..."), which is never an admin. Admin rights
come only from ADMIN_USER_IDS / admins.json; this file just says "this number is that person".
Numbers are compared in E.164 form (+ and digits only).
"""

import json
import re

from common import STATE_DIR

PATH = STATE_DIR / "identities.json"
_cache: tuple[float, dict] = (-1.0, {})


def norm_key(key: str) -> str:
    """"WA:+49 151-234" -> "wa:+49151234"; non-phone ids (slack:U1, tg:123) just lowercase the platform."""
    platform, _, ident = key.strip().partition(":")
    platform = platform.lower()
    if platform in ("wa", "im", "sig"):
        digits = re.sub(r"\D", "", ident)
        return f"{platform}:+{digits}" if digits else ""
    return f"{platform}:{ident.strip()}"


def _load() -> dict[str, list[str]]:
    global _cache
    try:
        mtime = PATH.stat().st_mtime
    except OSError:
        return {}
    if mtime != _cache[0]:
        try:
            raw = json.loads(PATH.read_text())
            data = {person: [k for k in (norm_key(x) for x in ids) if k] for person, ids in raw.items()
                    if isinstance(ids, list)}
        except Exception as e:  # a bad file must not take the bot down: nobody is mapped
            print(f"[identities] could not read {PATH}: {e!r}")
            data = {}
        _cache = (mtime, data)
    return _cache[1]


def person_of(key: str) -> str | None:
    key = norm_key(key)
    return next((p for p, ids in _load().items() if key in ids), None)


def resolve(key: str) -> tuple[str, str | None]:
    """(canonical user id, person name or None). The canonical id is the person's Slack id if mapped, else the key."""
    key = norm_key(key)
    person = person_of(key)
    if person:
        for k in _load()[person]:
            if k.startswith("slack:"):
                return k.split(":", 1)[1], person
    return key, person
