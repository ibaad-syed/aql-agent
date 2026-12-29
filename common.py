"""Config, persisted state, Slack helpers and the conversation id format shared by every part of the bot."""

import json
import os
import re
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("AGENT_STATE_DIR") or HERE / "state")
STATE_DIR.mkdir(exist_ok=True)


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        # .env wins over the shell: ~/.zshrc exports SLACK_* tokens for a different app
        os.environ[key.strip()] = value.strip().strip('"').strip("'")


load_env(HERE / ".env")

# The Slack identity the bot reads and posts as: a bot token (xoxb-, the app's own bot user; the normal case) or a
# user token (xoxp-, the bot answers as a person's account). Named USER_TOKEN for history; either works.
USER_TOKEN = os.environ.get("SLACK_BOT_TOKEN") or os.environ["SLACK_USER_TOKEN"]
BOT_NAME = os.environ.get("BOT_NAME", "AQL")
# Slack doesn't echo a bot token's own posts back as events, so with one the bot journals its posts when it sends them.
IS_BOT_TOKEN = USER_TOKEN.startswith("xoxb-")
APP_TOKEN = os.environ["SLACK_APP_TOKEN"]  # xapp-...
ALLOWED = {u.strip() for u in os.environ.get("ALLOWED_USER_IDS", "").split(",") if u.strip()}
# Other agents (bot users) whose messages reach the brain like a person's (non-admin). Everything else with a bot_id is ignored.
ALLOWED_BOTS = {u.strip() for u in os.environ.get("ALLOWED_BOT_USER_IDS", "").split(",") if u.strip()}
# How long an admin's last message in a 1:1 DM keeps their workers at admin rights (hours). Shared conversations: 12.
ADMIN_DM_WINDOW_H = float(os.environ.get("ADMIN_DM_WINDOW_H", "12") or 12)
WORK_DIR = os.path.expanduser(os.environ.get("WORK_DIR", "~"))  # where the brain and workers start
# Owners come from .env and can't be revoked; admins granted from Slack ("grant @user") persist in admins.json
OWNERS = {u.strip() for u in os.environ.get("ADMIN_USER_IDS", "").split(",") if u.strip()}
ADMINS_FILE = HERE / "admins.json"
ADMINS = OWNERS | set(json.loads(ADMINS_FILE.read_text()) if ADMINS_FILE.exists() else [])
PERMISSION_MODE = os.environ.get("PERMISSION_MODE", "auto")  # workers started for admins
OTHERS_PERMISSION_MODE = os.environ.get("OTHERS_PERMISSION_MODE", "plan")  # workers started for everyone else
CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
USE_CHROME = os.environ.get("USE_CHROME", "0") == "1"  # workers drive Chrome via the Claude in Chrome extension
API_PORT = int(os.environ.get("AGENT_API_PORT", "18790"))
BRAIN_MODEL = os.environ.get("BRAIN_MODEL", "")  # empty = Claude Code's default model
WORKER_MODEL = os.environ.get("WORKER_MODEL", "")
MEMORY_DIR = HERE / "memory"
FILES_DIR = HERE / "files"
TOOLS_DIR = HERE / "tools"
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "2"))  # workers running at once (each claude is ~300-500 MB)
LOCAL_MODEL = os.environ.get("LOCAL_MODEL", "gemma3:4b")  # Ollama model behind tools/local-llm (cheap jobs)
LOCAL_BRAIN_MODEL = os.environ.get("LOCAL_BRAIN_MODEL", "qwen3:4b")  # "use local": needs tool calling (gemma3 has none)

# If launched from inside another Claude Code session, inherited CLAUDE_* vars make the child `claude`
# try to borrow that host's login and fail. Strip them so it uses its own login.
CLEAN_ENV = {k: v for k, v in os.environ.items() if not (k.startswith("CLAUDE") or k in {"AI_AGENT", "BAGGAGE"})}
CLEAN_ENV["PATH"] = f"{TOOLS_DIR}:{HERE / '.venv/bin'}:{Path.home() / '.local/bin'}:{CLEAN_ENV.get('PATH', '/usr/local/bin:/usr/bin:/bin')}"
# Claude sign-in. CLAUDE_AUTH=token (default): the long-lived `claude setup-token` token in ~/.secrets/claude-oauth-token
# (~1 year, inference only) is the sign-in; a headless box has no browser login. CLAUDE_AUTH=login: the normal
# claude.ai login comes first (it alone carries Chrome control and claude.ai connectors), the token is the fallback.
_OAUTH_FILE = os.path.expanduser(os.environ.get("CLAUDE_TOKEN_FILE", "~/.secrets/claude-oauth-token"))
CLAUDE_AUTH = os.environ.get("CLAUDE_AUTH", "token")
_login_cache: dict = {"at": 0.0, "ok": CLAUDE_AUTH == "login"}


def mark_login_bad() -> None:
    """A run just failed to sign in: use the long-lived token from now on until the next status check says otherwise."""
    import time
    _login_cache.update(at=time.time(), ok=False)


def _token() -> dict:
    if not os.path.exists(_OAUTH_FILE):
        return {}
    tok = open(_OAUTH_FILE).read().strip()
    return {"CLAUDE_CODE_OAUTH_TOKEN": tok} if tok else {}


def claude_auth_env() -> dict:
    """{"CLAUDE_CODE_OAUTH_TOKEN": <token>} in token mode; in login mode {} while the login is valid for 1 h more."""
    import json, subprocess, time
    from datetime import datetime, timezone
    if CLAUDE_AUTH != "login":
        return _token()
    now = time.time()
    if now - _login_cache["at"] > 600:
        ok = False
        try:
            env = {k: v for k, v in CLEAN_ENV.items() if k != "CLAUDE_CODE_OAUTH_TOKEN"}
            out = subprocess.run([CLAUDE_BIN, "auth", "status"], env=env, capture_output=True, text=True, timeout=20).stdout
            st = json.loads(out)
            exp = st.get("loginExpiresAt")
            ok = bool(st.get("loggedIn")) and (not exp or datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp() - now > 3600)
        except Exception as e:
            print(f"[auth] status check failed: {e}")
        _login_cache.update(at=now, ok=ok)
    return {} if _login_cache["ok"] else _token()


JOURNAL_DIR = MEMORY_DIR / "journal"
_journal_lock = threading.Lock()


def journal(line: str) -> None:
    """Episodic memory: one line per thing that happened, in memory/journal/YYYY-MM-DD.md (local time)."""
    import time
    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    path = JOURNAL_DIR / f"{time.strftime('%Y-%m-%d')}.md"
    with _journal_lock:
        new = not path.exists()
        with path.open("a") as f:
            if new:
                f.write(f"# Journal {time.strftime('%A %Y-%m-%d')}\n\n")
            f.write(f"- {time.strftime('%H:%M')} {' '.join(line.split())[:400]}\n")


def recent_journal(lines: int = 60) -> str:
    days = sorted(JOURNAL_DIR.glob("*.md"))[-2:] if JOURNAL_DIR.exists() else []
    out: list[str] = []
    for d in days:
        out += [f"[{d.stem}] {ln[2:]}" for ln in d.read_text().splitlines() if ln.startswith("- ")]
    return "\n".join(out[-lines:])


def mode_for(user: str) -> str:
    return PERMISSION_MODE if user in ADMINS else OTHERS_PERMISSION_MODE


class JsonState:
    """A dict persisted to state/<name>.json on every save()."""

    def __init__(self, name: str, default):
        self.path = STATE_DIR / f"{name}.json"
        self.lock = threading.RLock()
        self.data = json.loads(self.path.read_text()) if self.path.exists() else default

    def save(self) -> None:
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2))
            tmp.replace(self.path)


# ---- conversation ids: "C123" (a DM / group DM / channel top level) or "C123/1796141145.438979" (a thread)
def conv_id(channel: str, thread_ts: str | None) -> str:
    return f"{channel}/{thread_ts}" if thread_ts else channel


PLATFORM_CONV = re.compile(r"[a-z]{2,10}:[^\s/]+")  # other platforms: "wa:+4915123456789" (see channels/); no threads


def parse_conv(conv: str) -> tuple[str, str | None]:
    if PLATFORM_CONV.fullmatch(conv):  # not Slack: the whole id is the "channel", there are no threads
        return conv, None
    channel, _, thread = conv.partition("/")
    if not re.fullmatch(r"[A-Z0-9]+", channel):
        raise ValueError(f"bad conversation id {conv!r} (expected C123 or C123/1796141145.438979)")
    return channel, thread or None


def to_mrkdwn(text: str) -> str:
    """Claude often answers in GitHub Markdown; Slack shows **bold**, "- " and [links](url) literally.
    Convert those outside code blocks: **x**/__x__ -> *x*, # headings -> *bold*, -/* bullets -> •, [t](u) -> <u|t>."""
    out, in_code = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            out.append(line)
            continue
        if not in_code:
            line = re.sub(r"^(\s*)#{1,6}\s+(.+?)\s*$", lambda m: f"{m.group(1)}**{m.group(2).strip('*')}**", line)
            line = re.sub(r"^(\s*)[-*]\s+", lambda m: "    " * (len(m.group(1).expandtabs(2)) // 2) + "• ", line)
            line = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"*{m.group(1) or m.group(2)}*", line)
            line = re.sub(r"(?<!!)\[([^\]]+)\]\((https?://[^)\s]+)\)", r"<\2|\1>", line)
        out.append(line)
    return "\n".join(out)


def chunks(text: str, size: int = 3500):
    for i in range(0, len(text), size):
        yield text[i : i + size]


class SlackNames:
    """Cached display names for users and conversations, for the headers the brain sees."""

    def __init__(self, client):
        self.client = client
        self.users: dict[str, str] = {}
        self.convs: dict[str, str] = {}

    def user(self, user: str) -> str:
        if not user:
            return "someone"
        if user not in self.users:
            try:
                info = self.client.users_info(user=user)["user"]
                self.users[user] = f"{info.get('real_name') or info.get('name')} <@{user}>"
            except Exception:
                return f"<@{user}>"
        return self.users[user]

    def conversation(self, channel: str) -> str:
        if channel not in self.convs:
            try:
                c = self.client.conversations_info(channel=channel)["channel"]
            except Exception:
                return channel
            if c.get("is_im"):
                self.convs[channel] = f"DM with {self.user(c.get('user', ''))}"
            elif c.get("is_mpim"):
                self.convs[channel] = "group DM"
            else:
                self.convs[channel] = f"#{c.get('name', channel)}"
        return self.convs[channel]
