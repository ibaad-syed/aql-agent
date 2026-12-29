"""The brain (one Claude session that hears all of Slack), its workers, the scheduler, and the local control API
that the `worker` / `schedule` tools call."""

import json
import os
import re
import secrets
import signal
import subprocess
import uuid
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from answer_guard import NUDGE, is_non_answer
import channels
import slackio
from claude_proc import ClaudeProc
import remote
from common import (ADMIN_DM_WINDOW_H, CLEAN_ENV, FILES_DIR, STATE_DIR, ADMINS, API_PORT, BRAIN_MODEL, HERE, WORKER_MODEL, MEMORY_DIR, OTHERS_PERMISSION_MODE, USE_CHROME, WORK_DIR, JsonState, BOT_NAME, MAX_WORKERS, LOCAL_BRAIN_MODEL, IS_BOT_TOKEN,
                    OWNERS, PERMISSION_MODE, _token, chunks, conv_id, journal, mode_for, parse_conv, to_mrkdwn)
import shadow
from prompts import NO_REPLY, DREAM, brain_prompt, worker_prompt

API_URL = f"http://127.0.0.1:{API_PORT}/api"
tokens: dict[str, tuple[str, str]] = {}  # AGENT_TOKEN -> ("brain", "") | ("worker", name)


# ---------------------------------------------------------------- the local model as the brain ("use local")
def local_brain_prompt() -> str:
    soul = HERE / "SOUL.md"
    who = soul.read_text()[:1500] if soul.exists() else ""
    return (f"You are {BOT_NAME}, an agent on a Raspberry Pi, talking with people in Slack. Right now your mind is "
            f"{LOCAL_BRAIN_MODEL}, a small model on this machine's CPU (no Claude), so you are slow and limited. Keep "
            f"answers short and plain. You can run shell commands with Bash (one at a time). Your notes are in "
            f"{MEMORY_DIR}. For anything hard, say it needs Claude: your owner types \"use opus\" to switch back. "
            f"Messages start with a [slack ...] header; your final text is the reply. Reply {NO_REPLY} to stay quiet."
            f"\n\n{who}")


def local_brain_env() -> dict[str, str]:
    """Point Claude Code at Ollama's Anthropic-compatible API (Ollama >= 0.14)."""
    return {"ANTHROPIC_BASE_URL": os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), "ANTHROPIC_AUTH_TOKEN": "ollama",
            "ANTHROPIC_API_KEY": "", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


# ---------------------------------------------------------------- health line (tools/health writes it every 5 min)
CAPACITY_LINE = STATE_DIR / "capacity-line.txt"
CAPACITY_FRESH_S = 15 * 60


def capacity_note() -> str:
    """'\n[machine: ...]' while the snapshot is under 15 min old, else '' (a stale number misleads)."""
    try:
        if time.time() - CAPACITY_LINE.stat().st_mtime > CAPACITY_FRESH_S:
            return ""
        line = " ".join(CAPACITY_LINE.read_text().split())[:300]
    except OSError:
        return ""
    return f"\n[machine: {line}]" if line else ""


def new_token(kind: str, name: str = "") -> str:
    tok = secrets.token_hex(16)
    tokens[tok] = (kind, name)
    return tok


MCP_DIR = STATE_DIR / "mcp"


def mcp_config(label: str, env: dict[str, str]) -> str:
    """Write an MCP config that runs mcp_tools.py with this process's identity; returns its path."""
    MCP_DIR.mkdir(exist_ok=True)
    path = MCP_DIR / f"{re.sub(r'[^a-z0-9-]+', '-', label.lower())}.json"
    cfg = {"mcpServers": {"bot": {"command": str(HERE / ".venv/bin/python"), "args": [str(HERE / "mcp_tools.py")],
                                    "env": {**{k: CLEAN_ENV[k] for k in ("PATH", "HOME", "AGENT_FAKE_SLACK") if k in CLEAN_ENV}, **env}}}}
    path.write_text(json.dumps(cfg))
    path.chmod(0o600)
    return str(path)


def ago(ts: float | None) -> str:
    if not ts:
        return "-"
    s = int(time.time() - ts)
    return f"{s}s" if s < 120 else f"{s // 60}m" if s < 7200 else f"{s // 3600}h" if s < 172800 else f"{s // 86400}d"


class Slack:
    """Posting with markdown conversion and chunking."""

    def __init__(self, client):
        self.client = client

    def post(self, conv: str, text: str) -> None:
        if channels.is_foreign(conv):  # another platform (wa:...): its adapter formats, chunks, journals and sends
            channels.send(conv, text)
            return
        channel, thread = parse_conv(conv)
        if IS_BOT_TOKEN:
            journal(f"[{conv}] you: {text}")
        for part in list(chunks(to_mrkdwn(text))) or ["(no output)"]:
            self.client.chat_postMessage(channel=channel, thread_ts=thread, text=part)


class Convs:
    """Every conversation the bot has heard from, with recent human senders (used for permission checks)."""

    def __init__(self):
        self.state = JsonState("convs", {})

    def known(self, conv: str) -> bool:
        """A conversation the bot has heard from, or a thread in a channel it has (e.g. the new daily thread it just
        started with slack_say: nobody has written there yet, and workers for it failed with "unknown conversation")."""
        if conv in self.state.data:
            return True
        channel, _, thread = conv.partition("/")
        return bool(thread) and any(c.partition("/")[0] == channel for c in self.state.data)

    def heard(self, conv: str, user: str, ts: str, kind: str, name: str) -> bool:
        """Record a human message; returns True if this conversation is new to the bot."""
        with self.state.lock:
            new = conv not in self.state.data
            c = self.state.data.setdefault(conv, {"kind": kind, "name": name, "senders": []})
            c["name"], c["last"] = name, time.time()
            c["senders"] = (c["senders"] + [[float(ts), user]])[-50:]
            self.state.save()
        return new

    def mode_for_request(self, conv: str, user: str) -> tuple[str, str]:
        """Permission mode for work requested in `conv` on behalf of `user`, plus a reason when downgraded.
        Admin only if the admin actually wrote in this conversation recently (12h; ADMIN_DM_WINDOW_H in a 1:1 DM) and, in shared conversations,
        nobody without admin rights spoke after them (so they can't borrow the admin's access)."""
        if user not in ADMINS:
            return OTHERS_PERMISSION_MODE, ""
        c = self.state.data.get(conv)
        if not c:
            return OTHERS_PERMISSION_MODE, f"<@{user}> hasn't written in {conv}"
        mine = [ts for ts, u in c["senders"] if u == user]
        # A 1:1 DM can't be borrowed by anyone else, so it may trust an older message (ADMIN_DM_WINDOW_H, e.g. an
        # owner who only talks on weekends); shared conversations keep the short window.
        hours = ADMIN_DM_WINDOW_H if c["kind"] == "im" else 12
        if not mine or time.time() - mine[-1] > hours * 3600:
            return OTHERS_PERMISSION_MODE, f"<@{user}> hasn't written in {conv} in the last {hours:g}h"
        if c["kind"] != "im" and any(ts > mine[-1] and u not in ADMINS for ts, u in c["senders"]):
            return OTHERS_PERMISSION_MODE, "someone without admin rights wrote after them in this conversation"
        return mode_for(user), ""


class Brain:
    """One long-lived Claude session that every Slack message, worker report and schedule event flows into.
    It has full tools for quick things and hands longer work to workers so it stays responsive."""

    STUCK_AFTER = 10 * 60  # 45 min on the local model (a reply takes ~15 min there)

    def __init__(self, slack: Slack):
        self.slack = slack
        self.state = JsonState("brain", {"session_id": None})
        self.state.data.setdefault("model", BRAIN_MODEL or "opus")
        self.proc: ClaudeProc | None = None
        self.lock = threading.RLock()
        self.inflight: list[str] = []  # messages sent since the last turn ended (re-sent if the process dies)
        self.turn_convs: set[str] = set()  # conversations with human messages in the current turn
        self.posted: dict[str, float] = {}  # conv -> last time the account posted there
        self.retries = 0
        self.stopping = False
        threading.Thread(target=self._watchdog, name="brain-watchdog", daemon=True).start()

    def _spawn(self) -> None:
        # Slack is trusted (only ALLOWED_USER_IDS in this workspace reach it), so the brain has the same full toolset as
        # a worker; the "bot" MCP tools add Slack, workers and schedules.
        env = {"AGENT_TOKEN": new_token("brain"), "AGENT_API": API_URL}
        model = self.state.data.get("model") or "opus"
        local = model == "local"
        if local:  # Claude Code against Ollama's Anthropic-compatible API, slimmed: the CPU reads ~20 prompt tokens/s,
            # so the full brain prompt + every tool (~20K tokens) would take ~20 min before the first word. Bash only,
            # a short system prompt, no MCP tools: its final text is posted to the one conversation that spoke.
            env.update(local_brain_env())
            args = ["--permission-mode", PERMISSION_MODE, "--tools", "Bash", "--system-prompt", local_brain_prompt(),
                    "--model", LOCAL_BRAIN_MODEL]
        else:
            args = ["--permission-mode", PERMISSION_MODE, "--mcp-config", mcp_config("brain", env),
                    "--append-system-prompt", brain_prompt(), "--model", model]
        sid = self.state.data["session_id"]
        new_sid = None
        if not sid:
            new_sid = self.state.data["session_id"] = str(uuid.uuid4())
            self.state.save()
        self.proc = ClaudeProc("brain", args, WORK_DIR, env, self._on_result, self._on_exit, resume=sid, session_id=new_sid,
                               auth=not local)
        self.proc.start()
        print(f"[brain] started pid {self.proc.pid} on {model} (resume {self.state.data['session_id']})")

    BRAINS = ("opus", "sonnet", "haiku", "local")

    def model(self) -> str:
        return self.state.data.get("model") or "opus"

    def set_model(self, model: str) -> str:
        """Switch the brain's model (admin chat command). A new session starts: a model change mid-session mixes two
        minds' context and the local model can't read a long Claude transcript anyway. Memory and journal carry over."""
        if model not in self.BRAINS:
            raise ValueError(f"brain must be one of {', '.join(self.BRAINS)}")
        with self.lock:
            old = self.model()
            self.state.data["model"], self.state.data["session_id"] = model, None
            self.state.save()
            proc, self.proc = self.proc, None
            self.inflight, self.turn_convs = [], set()  # so the old process's exit re-sends nothing
        if proc:
            proc.kill()
        journal(f"brain switched from {old} to {model} (new session)")
        return old

    def deliver(self, text: str, conv: str | None = None, human: bool = False) -> None:
        with self.lock:
            if not self.proc or not self.proc.alive():
                self._spawn()
            if human and conv:
                self.turn_convs.add(conv)
            self.inflight.append(text)  # raw: a re-send gets a fresh capacity line, not a second one
            self.proc.send(text + capacity_note())

    def note_post(self, conv: str) -> None:
        self.posted[conv] = time.time()

    def interrupt(self) -> None:
        with self.lock:
            if self.proc:
                self.proc.interrupt()

    def _on_result(self, result: str, is_error: bool, waiting: bool = False) -> None:
        with self.lock:
            started = self.proc.turn_started if self.proc else 0
            convs, inflight = self.turn_convs, self.inflight
            self.turn_convs, self.inflight = set(), []
            if self.proc and self.proc.session_id:
                self.state.data["session_id"] = self.proc.session_id
                self.state.save()
        text = (result or "").strip()
        if is_error:
            print(f"[brain] turn failed: {text[:300]}")
            if "authenticat" in text.lower():
                self._login_failed(text)
            if self.retries < 2 and inflight:
                self.retries += 1
                time.sleep(10 * self.retries)
                for msg in inflight:
                    self.deliver(msg, next(iter(convs), None) if len(convs) == 1 else None, human=bool(convs))
                return
            for conv in convs:
                self.slack.post(conv, f":x: I hit an error and couldn't answer this: {text[:300] or 'unknown error'}")
            self.retries = 0
            return
        self.retries = 0
        if shadow.enabled():  # shadow mode: log whether the brain spoke in each conversation (before the fallback post)
            spoke = bool(text) and text != NO_REPLY and not text.endswith(NO_REPLY) and not text.startswith(NO_REPLY) and len(convs) == 1
            shadow.turn_end(convs, {c: spoke or self.posted.get(c, 0) >= started for c in convs})
        # Fallback: a final text answer for a single conversation that the brain didn't post itself
        if text and text != NO_REPLY and not text.endswith(NO_REPLY) and not text.startswith(NO_REPLY) and len(convs) == 1:
            conv = next(iter(convs))
            if self.posted.get(conv, 0) < started:
                self.slack.post(conv, text)
        elif text and text != NO_REPLY and not text.endswith(NO_REPLY) and not text.startswith(NO_REPLY) and len(convs) > 1:
            # Several conversations spoke, so there's no single place to post it: never drop it silently
            print(f"[brain] final answer not posted ({len(convs)} convs); asking the brain to post it")
            self.deliver("[system] Your last final answer was NOT posted, because several conversations spoke in that "
                         f"turn ({', '.join(sorted(convs))}) and a final answer only auto-posts when one did. If it "
                         "still needs to reach someone, post it now with slack_say to the right conv; otherwise reply "
                         f"{NO_REPLY}. Your answer was:\n\n{text[:3000]}")

    def _login_failed(self, text: str) -> None:
        """Claude sign-in failed (a login once expired overnight, every turn failed and nobody was told).
        Switch to the long-lived token, restart the brain on it, and tell the owner once per 6 h straight from the bot."""
        from common import mark_login_bad
        mark_login_bad()
        proc = self.proc
        if proc:
            threading.Thread(target=proc.kill, daemon=True).start()
        now = time.time()
        if now - getattr(self, "_login_alert_at", 0) > 6 * 3600:
            self._login_alert_at = now
            for owner in sorted(OWNERS)[:1]:
                try:
                    dm = self.slack.client.conversations_open(users=owner)["channel"]["id"]
                    self.slack.post(dm, ":warning: my Claude sign-in failed and I'm retrying. If I stay quiet, the token in "
                                    f"~/.secrets/claude-oauth-token may have expired (`claude setup-token` makes a new one). error: {text[:200]}")
                except Exception as e:
                    print(f"[brain] could not tell the owner about the sign-in failure: {e!r}")

    def _on_exit(self, code: int) -> None:
        if self.stopping:
            return
        with self.lock:
            pending = self.inflight
            self.inflight = []
            convs = self.turn_convs
        print(f"[brain] died (code {code}); restarting and re-sending {len(pending)} message(s)")
        time.sleep(3)
        for msg in pending:
            self.deliver(msg, next(iter(convs), None) if len(convs) == 1 else None, human=bool(convs))

    def _watchdog(self) -> None:
        while True:
            time.sleep(30)
            p = self.proc
            limit = self.STUCK_AFTER * (4.5 if self.model() == "local" else 1)
            if p and p.busy and time.time() - p.turn_started > limit:
                print(f"[brain] turn ran over {limit / 60:.0f} min; interrupting")
                try:
                    p.interrupt()
                    time.sleep(5)
                    self.deliver("[system] Your last turn ran over 10 minutes and was interrupted, so every other "
                                 "conversation was waiting. Hand long work to a worker. Check whether anything you were "
                                 "handling still needs an answer.")
                except Exception as e:
                    print(f"[brain] watchdog: {e!r}")

    def shutdown(self) -> None:
        self.stopping = True
        if self.proc:
            self.proc.kill()


def _quiet(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as e:
        print(f"[remote] {fn.__name__} failed: {e!r}")


def remote_note(machine: str) -> str:
    m = remote.machine(machine)
    return (f"\n\n## You run on another computer: {machine}\n"
            f"{BOT_NAME} started you over ssh on {machine} ({m.get('note') or m['ssh']}), not on its own machine. Ignore "
            f"the paths, tools and limits above that belong to {BOT_NAME}'s machine (its memory folder, local-llm, the "
            "RAM cap): you have this computer's shell, files and its own tools. You have no slack_* or worker_* tools "
            "here. Post progress with `aql-say \"text\"` (on your PATH); your final answer is still posted for you. "
            "Leave things on this computer as you found them (other people's terminals, apps and running jobs are "
            "theirs), and clean up scratch files you made.")


class Workers:
    IDLE_CLOSE = 30 * 60  # keep a finished worker's process around this long for instant follow-ups
    MAX_MINUTES = int(os.environ.get("WORKER_MAX_MINUTES", "360"))  # default cap on one stretch of work (start or resume)

    def __init__(self, slack: Slack, brain: Brain, convs: Convs, names):
        self.slack, self.brain, self.convs, self.names = slack, brain, convs, names
        self.state = JsonState("workers", {})
        self.procs: dict[str, ClaudeProc] = {}
        self.lock = threading.RLock()
        self.say_times: dict[str, list[float]] = {}
        threading.Thread(target=self._reaper, name="worker-reaper", daemon=True).start()

    # ---- lifecycle
    def _unique(self, name: str) -> str:
        base = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:40] or "task"
        name, i = base, 2
        while name in self.state.data:
            name, i = f"{base}-{i}", i + 1
        return name

    def start(self, name: str, conv: str, user: str, mode: str, task: str, quiet: bool = False,
              continue_of: str | None = None, origin: str = "brain",
              max_minutes: int | None = None, machine: str | None = None) -> dict:
        machine = None if machine in (None, "", "here", "local") else machine
        if machine:
            remote.worker_machine(machine)  # unknown or ssh-only -> error now, not after the spawn
            if user not in ADMINS or mode != PERMISSION_MODE:
                raise ValueError("only admins' workers run on other computers")
            if continue_of and (self.state.data.get(continue_of) or {}).get("machine") != machine:
                raise ValueError("continue_from needs a worker that ran on that same machine (its session lives there)")
        if conv:  # "" = a background system job with no Slack conversation (e.g. the nightly dream)
            parse_conv(conv)
        # the cap is this machine's RAM: workers on other computers cost it only an ssh, so they don't count
        running = [n for n, r in self.state.data.items() if r["status"] in ("running", "stopping") and not r.get("machine")]
        if not machine and len(running) >= MAX_WORKERS:  # a small machine: a few Claude sessions at once is all the RAM allows
            raise ValueError(f"{len(running)} workers already running ({', '.join(running)}); the cap is {MAX_WORKERS} "
                             "(MAX_WORKERS). Wait for one to finish, stop one, or fold this into a running one with worker_send.")
        resume = None
        if continue_of:
            old = self.state.data.get(continue_of)
            if not old or not old.get("session_id"):
                raise ValueError(f"no worker named {continue_of!r} with a session to continue")
            resume = old["session_id"]
        with self.lock:
            name = self._unique(name)
            rec = {"name": name, "conv": conv, "for": user, "asker": self.names.user(user), "mode": mode, "task": task,
                   "quiet": quiet, "origin": origin, "continue_of": continue_of, "status": "running",
                   "started": time.time(), "ended": None, "session_id": resume or str(uuid.uuid4()), "last_result": "",
                   "pid": None, "resumes": 0, "answered": False, "machine": machine,
                   "max_minutes": int(max_minutes or self.MAX_MINUTES), "run_since": time.time()}
            self.state.data[name] = rec
            self.state.save()
        intro = f"[task from {BOT_NAME}'s brain, for {rec['asker']}, conversation {conv}]\n{task}"
        if quiet:
            intro += f"\n\n(Scheduled/background run: if there's nothing worth reporting, your final answer is exactly {NO_REPLY}.)"
        try:
            self._spawn(rec, resume, new_session=None if resume else rec["session_id"])
        except Exception:  # e.g. the other computer is unreachable: don't leave a "running" worker behind
            with self.lock:
                rec["status"], rec["ended"] = "failed", time.time()
                self.state.save()
            raise
        self.procs[name].send(intro)
        print(f"[worker {name}] started for {user} in {conv} ({mode}, {origin}{', on ' + machine if machine else ''})")
        journal(f"worker {name} started for {rec['asker']} in {conv or '(no conv)'}: {task}")
        return rec

    def _spawn(self, rec: dict, resume: str | None, new_session: str | None = None) -> None:
        user = rec["for"]
        person = HERE / "people" / user
        rules = (person / "CLAUDE.md").read_text() if (person / "CLAUDE.md").exists() else ""
        skills = str(person / "skills") if (person / "skills").exists() else None
        args = ["--permission-mode", rec["mode"], "--append-system-prompt", worker_prompt(rec["asker"], rec["mode"], rules, skills)]
        if USE_CHROME:
            args.append("--chrome")
        if WORKER_MODEL:
            args += ["--model", WORKER_MODEL]
        channel, thread = parse_conv(rec["conv"]) if rec["conv"] else ("", None)
        env = {"SLACK_CHANNEL": channel, "SLACK_THREAD_TS": thread or "", "AGENT_TOKEN": new_token("worker", rec["name"]),
               "AGENT_API": API_URL, "WORKER_NAME": rec["name"]}
        name = rec["name"]
        wrap = first = None
        if rec.get("machine"):  # another computer, over ssh (remote.py): no MCP tools there, aql-say for progress
            m = rec["machine"]
            prompt = args[args.index("--append-system-prompt") + 1] + remote_note(m)
            if not remote.is_gui(m):
                args = [a for a in args if a != "--chrome"]
            elif "--chrome" not in args:  # a GUI-session machine (machines.json "gui": true) always gets browser control
                args.append("--chrome")
            i = args.index("--append-system-prompt")
            del args[i:i + 2]
            ssh_argv, info = remote.prepare(m, name, prompt, {"AGENT_TOKEN": env["AGENT_TOKEN"], "WORKER_NAME": name},
                                            API_PORT)
            wrap = lambda claude_args: [*ssh_argv, remote.command(m, info, claude_args)]
            if remote.wants_token(m):
                first = _token().get("CLAUDE_CODE_OAUTH_TOKEN")
                if not first:
                    raise remote.RemoteError(f"{m} needs this bot's Claude token (auth \"token\") and there is none; "
                                             "set CLAUDE_TOKEN_FILE, or \"auth\": \"own\" for that machine")
        else:
            args += ["--mcp-config", mcp_config(f"worker-{rec['name']}", env)]
        proc = ClaudeProc(f"worker {name}", args, WORK_DIR, env,
                          on_result=lambda r, e, w: self._on_result(name, r, e, w),
                          on_exit=lambda code: self._on_exit(name, code), resume=resume, session_id=new_session,
                          wrap=wrap, first_line=first)
        proc.start()
        with self.lock:
            self.procs[name] = proc
            rec["pid"] = proc.pid
            self.state.save()

    HOLD_SECS = 5 * 60  # longest an answer given while background tasks run is held back
    MAX_NUDGES = 2  # non-answer turns ("Waiting for that notification.") resumed per stretch before we give up

    def _on_result(self, name: str, result: str, is_error: bool, waiting: bool = False) -> None:
        """A worker turn ended. An answer given while background commands still run is held: the next real answer
        replaces it (so "I'll wait for it" filler is dropped), a NO_REPLY once they finish posts it (so it's never
        lost), and if the background tasks run past HOLD_SECS it's posted anyway."""
        rec = self.state.data[name]
        proc = self.procs.get(name)
        text = (result or "").strip()
        if rec["status"] == "stopping":
            return  # stop() kills the process; _on_exit reports it
        quiet = not text or text == NO_REPLY or text.endswith(NO_REPLY) or text.startswith(NO_REPLY)
        if not is_error and is_non_answer(text):  # filler is never held or posted (answer_guard.py)
            print(f"[worker {name}] non-answer: {text!r}")
            filler, quiet = text, True
        else:
            filler = None
        with self.lock:
            rec["session_id"] = (proc.session_id if proc else None) or rec["session_id"]
            if waiting and not is_error:
                if not quiet:
                    rec["held"], rec["held_at"] = text[:4000], time.time()
                self.state.save()
                print(f"[worker {name}] turn ended, waiting on background tasks: {', '.join(proc.bg_tasks) if proc else '?'}"
                      + (" (answer held)" if not quiet else ""))
                if not quiet:
                    threading.Timer(self.HOLD_SECS, self._flush_held, args=(name, rec["held_at"])).start()
                return
            held = rec.pop("held", None)
            rec.pop("held_at", None)
            post = text if (not quiet or is_error) else held
            if filler and not post and rec.get("nudges", 0) < self.MAX_NUDGES and proc and proc.alive():
                rec["nudges"] = rec.get("nudges", 0) + 1
                self.state.save()
                nudge = True
            else:
                nudge = False
        if nudge:
            journal(f"worker {name} ended its turn waiting ({filler!r}); nudged, not posted")
            self.brain.deliver(f"[worker {name} ended its turn waiting; nudged | conv={rec['conv']} | for {rec['asker']}] "
                               f"It said {filler!r} (not posted) and was resumed to wait in the foreground. Reply {NO_REPLY}.")
            proc.send(NUDGE.format(text=filler[:120]))
            return
        with self.lock:
            if post and not is_error:
                rec["answered"] = True
            if post:
                rec["last_result"] = post[:4000]
            rec["ended"] = time.time()
            rec["status"] = "failed" if is_error else "idle"
            answered = rec.get("answered", False)
            to_brain = rec.pop("brain_turn", False)
            self.state.save()
        self._deliver_answer(rec, post, is_error, finished=True, answered=answered, to_brain=to_brain,
                             note=f"its non-answer {filler!r} was dropped after {self.MAX_NUDGES} nudges" if filler and not post else "")

    def _flush_held(self, name: str, held_at: float) -> None:
        rec = self.state.data.get(name)
        if not rec or rec.get("held_at") != held_at or rec["status"] != "running":
            return  # already replaced, posted, or the worker moved on
        with self.lock:
            post = rec.pop("held")
            rec.pop("held_at")
            rec["answered"], rec["last_result"] = True, post
            self.state.save()
        proc = self.procs.get(name)
        bg = ", ".join(proc.bg_tasks) if proc and proc.bg_tasks else "background tasks"
        self._deliver_answer(rec, post, False, finished=False, answered=True, note=f"still running {bg}",
                             to_brain=rec.get("brain_turn", False))

    def _deliver_answer(self, rec: dict, post: str | None, is_error: bool, finished: bool, answered: bool, note: str = "",
                        to_brain: bool = False) -> None:
        """to_brain: the turn was started by the brain's worker_send, so its final text is a reply to the brain's note,
        not to the person (once, a worker's answer to a brain note landed in the person's thread). It goes to the brain;
        the worker can still slack_say, and the brain posts it if the person needs it."""
        name = rec["name"]
        if is_error and post and "authenticat" in post.lower():
            from common import mark_login_bad
            mark_login_bad()  # next workers start on the long-lived token
        if to_brain and post and not is_error:
            journal(f"worker {name} answered the brain: {post}")
            self.brain.deliver(f"[worker {name} replied to your worker_send | conv={rec['conv']} | for {rec['asker']} | "
                               f"NOT posted to Slack{'; ' + note if note else ''}]\n{post[:3000]}\n(If this is the person's "
                               f"answer, post it to conv={rec['conv']} with slack_say; otherwise reply {NO_REPLY}.)")
            return
        if is_error:
            journal(f"worker {name} failed: {post}")
        elif post:
            journal(f"worker {name} answered: {post}")
        if not rec["conv"]:
            return
        recap_dropped = False
        if is_error:
            self.slack.post(rec["conv"], f":x: `{name}` hit an error: {(post or '')[:500] or 'unknown error'}")
        elif post and finished and self._worker_posted_since(rec["conv"], name, rec.get("run_since") or rec.get("started") or 0):
            # The person once got the same result 3 times (2 slack_say posts + the final recap). The worker already
            # answered in the conv this turn, so its final text is a recap for me, not for the person.
            recap_dropped = True
            journal(f"worker {name}: final recap not posted (it already posted in the conv this turn)")
        elif post:
            self.slack.post(rec["conv"], post)
        # A worker started for a person's ask (not a schedule or a quiet background job) that ends with no answer may
        # have left the ask hanging: make the brain check instead of inviting NO_REPLY.
        unanswered = finished and not post and not answered and not rec.get("quiet") and rec.get("origin") == "brain"
        how = ("error" if is_error else "it already posted its answer in the conv; this final recap was NOT posted" if recap_dropped
               else "answer posted to the conv" if post
               else "done; its answer was already posted earlier" if answered
               else "ended with NO final answer to a person's ask" if unanswered else "stayed quiet (nothing to report)")
        if note:
            how += f"; {note}" + ("" if finished else ", it may report again")
        journal(f"worker {name} {'finished' if finished else 'still running'}: {how}")
        follow = (f"(It was started for {rec['asker']}'s ask but gave no final answer. Check its progress posts in the conv "
                  "(slack_read) and worker_show: if the ask isn't fully answered there, post the outcome, or what is "
                  f"missing and who owns the next step, to conv={rec['conv']} now. Reply {NO_REPLY} only if it was.)"
                  if unanswered else f"(No need to repeat it. Reply {NO_REPLY} unless there's something to add or follow up.)")
        self.brain.deliver(f"[worker {name} {'finished' if finished else 'answered'} | conv={rec['conv']} | for {rec['asker']} | {how}]\n"
                           f"{(post or '')[:1500]}\n{follow}")

    @staticmethod
    def _worker_posted_since(conv: str, name: str, since: float) -> bool:
        """Did worker `name` post (its `name`-tagged slack_say) in conv after `since`? Fails open (False)."""
        try:
            if channels.is_foreign(conv):
                return False
            channel, thread = parse_conv(conv)
            c = slackio.client()
            msgs = (c.conversations_replies(channel=channel, ts=thread, limit=200)["messages"] if thread
                    else c.conversations_history(channel=channel, oldest=str(since), limit=50)["messages"])
            tag = f"`{name}`"
            return any(float(m.get("ts", 0)) >= since and (m.get("text") or "").startswith(tag) for m in msgs)
        except Exception as e:
            print(f"[worker {name}] posted-since check failed: {e!r}")
            return False

    def _on_exit(self, name: str, code: int) -> None:
        rec = self.state.data.get(name)
        with self.lock:
            self.procs.pop(name, None)
            if not rec:
                return
            if getattr(self, "shutting_down", False):  # bot is restarting: leave it "running" so recover() resumes it
                return
            stopped = rec["status"] == "stopping"
            crashed = rec["status"] == "running"
            rec["pid"] = None
            if stopped:
                rec["status"], rec["ended"] = "stopped", time.time()
            elif crashed:
                rec["status"], rec["ended"] = "failed", time.time()
            elif rec["status"] == "idle":
                rec["status"] = "done"
            self.state.save()
        if stopped and rec.pop("capped", None):
            self.state.save()
            self.brain.deliver(f"[worker {name} stopped | conv={rec['conv']} | for {rec['asker']}] It ran past its "
                               f"{rec.get('max_minutes')}-minute cap and was stopped (including its background commands). "
                               f"It keeps its context: `worker send {name} \"...\"` resumes it for another stretch, if the "
                               f"work is still worth it. Tell the person if it matters.")
        elif stopped:
            self.brain.deliver(f"[worker {name} stopped | conv={rec['conv']}] Stopped on request (including its background "
                               f"commands). It keeps its context: `worker send {name} \"...\"` resumes it.")
        elif crashed:
            self.brain.deliver(f"[worker {name} crashed | conv={rec['conv']} | exit {code}] It died mid-task. "
                               f"`worker show {name}` for its last activity; `worker send {name} \"continue\"` resumes it.")

    def send(self, name: str, text: str) -> str:
        rec = self.state.data.get(name)
        if not rec:
            raise ValueError(f"no worker named {name!r}")
        proc = self.procs.get(name)
        if not (proc and proc.alive()):
            if not rec.get("session_id"):
                raise ValueError(f"{name} has no session to resume")
            self._spawn(rec, rec["session_id"])
            proc = self.procs[name]
        was_busy = proc.busy
        with self.lock:
            if rec["status"] != "running":
                rec["run_since"] = time.time()
            rec["status"], rec["ended"], rec["answered"], rec["nudges"] = "running", None, False, 0
            if not was_busy:  # this turn is the brain's: its final text goes back to the brain (_deliver_answer)
                rec["brain_turn"] = True
            self.state.save()
        proc.send(f"[message from the brain]\n{text}" + ("" if was_busy else
                  "\n\n(Your final text for this turn goes back to the brain, not to Slack. To tell the person "
                  "something, use slack_say.)"))
        return f"{name}: " + ("delivered mid-task (it sees it at its next step)" if was_busy else "resumed with your message")

    def stop(self, name: str) -> str:
        rec = self.state.data.get(name)
        proc = self.procs.get(name)
        if not rec:
            raise ValueError(f"no worker named {name!r}")
        if not (proc and proc.alive() and (proc.busy or proc.bg_tasks or rec["status"] == "running")):
            return f"{name} isn't running ({rec['status']})"
        with self.lock:
            rec["status"] = "stopping"
            self.state.save()
        # End the whole process group (its background commands too); the session stays resumable.
        def kill():
            try:
                proc.kill()
                if rec.get("machine"):  # closing ssh may leave claude running there
                    remote.kill_session(rec["machine"], rec.get("session_id") or proc.session_id or "")
            except Exception as e:
                print(f"[worker {name}] kill failed: {e!r}")
        threading.Thread(target=kill, daemon=True).start()
        return f"stopping {name}"

    def stop_conv(self, conv: str) -> list[str]:
        names = [n for n, r in self.state.data.items() if r["conv"] == conv and r["status"] == "running"]
        for n in names:
            self.stop(n)
        return names

    # ---- views
    def list(self, all_: bool = False) -> str:
        rows = sorted(self.state.data.values(), key=lambda r: r["started"], reverse=True)
        if not all_:
            rows = [r for r in rows if r["status"] in ("running", "stopping") or time.time() - (r["ended"] or 0) < 6 * 3600][:30]
        if not rows:
            return "no workers (recently)"
        out = []
        for r in rows:
            p = self.procs.get(r["name"])
            busy = f"running {ago(r['started'])}" if r["status"] == "running" else f"{r['status']} {ago(r['ended'])} ago"
            last = (p.activity[-1] if p and p.activity else "")[:100]
            out.append(f"{r['name']}{' @' + r['machine'] if r.get('machine') else ''} | {busy} | conv={r['conv']} | for {r['asker']} | {r['mode']} | {r['task'][:80]!r}"
                       + (f" | last: {last}" if last and r["status"] == "running" else ""))
        return "\n".join(out)

    def show(self, name: str) -> str:
        r = self.state.data.get(name)
        if not r:
            raise ValueError(f"no worker named {name!r}")
        p = self.procs.get(name)
        where = ""
        lines = [f"{name}: {r['status']} | conv={r['conv']} | for {r['asker']} | mode {r['mode']} | started {ago(r['started'])} ago{where}",
                 f"task: {r['task'][:1500]}", "recent activity:", *(list(p.activity)[-15:] if p else ["(process not running)"]),
                 f"last answer: {r['last_result'][:1500] or '-'}"]
        return "\n".join(lines)

    # ---- maintenance
    def _reaper(self) -> None:
        while True:
            time.sleep(60)
            for name, rec in list(self.state.data.items()):
                p = self.procs.get(name)
                cap = rec.get("max_minutes") or self.MAX_MINUTES
                if rec["status"] == "running" and time.time() - (rec.get("run_since") or rec["started"]) > cap * 60:
                    rec["capped"] = True
                    if self.stop(name).startswith("stopping"):
                        print(f"[worker {name}] ran past its {cap}-minute cap; stopping it")
                    else:
                        rec.pop("capped")
                idle_long = rec["status"] in ("idle", "stopped", "failed", "done") and time.time() - (rec["ended"] or 0) > self.IDLE_CLOSE
                if p and idle_long and rec["status"] != "done" and not p.busy and not p.bg_tasks:
                    threading.Thread(target=p.close, daemon=True).start()

    def recover(self) -> None:
        """After a restart: kill leftovers of the previous run and resume workers that were mid-task (once)."""
        for name, rec in list(self.state.data.items()):
            pid = rec.get("pid")
            if pid:
                try:
                    os.killpg(pid, signal.SIGTERM)
                except Exception:
                    pass
                rec["pid"] = None
            if rec["status"] in ("idle", "stopped"):
                rec["status"] = "done" if rec["status"] == "idle" else "stopped"
            if rec["status"] in ("running", "stopping"):
                if rec["resumes"] < 2 and rec.get("session_id"):
                    rec["resumes"] += 1
                    rec["status"], rec["run_since"] = "running", time.time()
                    self.state.save()
                    try:
                        self._spawn(rec, rec["session_id"])
                    except Exception as e:  # its other computer is unreachable now: report it, keep the bot starting
                        rec["status"], rec["ended"] = "failed", time.time()
                        self.brain.deliver(f"[worker {name} lost | conv={rec['conv']}] Couldn't resume it after the restart "
                                           f"({str(e)[:200]}). `worker send {name} \"continue\"` retries.")
                        continue
                    self.procs[name].send("[system] The bot restarted while you were working. Continue the task where you "
                                          "left off (check what you already did first; don't redo finished steps). Background commands and "
                                          "subagents you started were killed by the restart: re-run what you still need, and don't end "
                                          "your turn with NO_REPLY while the task isn't done.")
                    print(f"[worker {name}] resumed after restart")
                else:
                    rec["status"], rec["ended"] = "failed", time.time()
                    self.brain.deliver(f"[worker {name} lost | conv={rec['conv']}] The bot restarted while it was working and "
                                       "it couldn't be resumed. Tell the person if the work still matters.")
        self.state.save()

    def shutdown(self) -> None:
        self.shutting_down = True
        for p in list(self.procs.values()):
            p.kill()
        far = [(r["machine"], r.get("session_id")) for r in self.state.data.values()
               if r.get("machine") and r["status"] in ("running", "stopping", "idle")]
        ts = [threading.Thread(target=lambda m=m, s=s: _quiet(remote.kill_session, m, s or ""), daemon=True) for m, s in far]
        for t in ts:
            t.start()
        for t in ts:
            t.join(8)


# ---------------------------------------------------------------- scheduler
def _cron_field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = map(int, part.split("-"))
        else:
            a = b = int(part)
        if a < lo or b > hi or a > b or step < 1:
            raise ValueError(f"{spec!r} is out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


def parse_when(when: str) -> dict:
    w = when.strip().lower()
    if m := re.fullmatch(r"every\s+(\d+)\s*(m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)", w):
        n, unit = int(m.group(1)), m.group(2)[0]
        secs = n * {"m": 60, "h": 3600, "d": 86400}[unit]
        if secs < 60:
            raise ValueError("minimum interval is 1 minute")
        return {"kind": "every", "seconds": secs}
    if m := re.fullmatch(r"once\s+(\d{4}-\d{2}-\d{2})[ t](\d{1,2}:\d{2})", w):
        at = datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M").timestamp()
        return {"kind": "once", "at": at}
    fields = w.split()
    if len(fields) != 5:
        raise ValueError('use a 5-field cron expression ("0 9 * * 1-5"), "every 30m", or "once 2026-12-02 15:00"')
    for f, (lo, hi) in zip(fields, [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]):
        _cron_field(f, lo, hi)
    return {"kind": "cron", "expr": w}


def cron_matches(expr: str, t: datetime) -> bool:
    mi, h, dom, mon, dow = expr.split()
    dows = {d % 7 for d in _cron_field(dow, 0, 7)}
    day_ok = (t.day in _cron_field(dom, 1, 31)) if dom != "*" else True
    dow_ok = ((t.isoweekday() % 7) in dows) if dow != "*" else True
    day = (day_ok or dow_ok) if dom != "*" and dow != "*" else (day_ok and dow_ok)  # classic cron OR rule
    return t.minute in _cron_field(mi, 0, 59) and t.hour in _cron_field(h, 0, 23) and t.month in _cron_field(mon, 1, 12) and day


def script_ok(user: str, admin_ok: bool, command: str) -> None:
    """A script job runs a shell command with the bot's full rights, so only admins' jobs may have one (asked for
    by the admin; not downgraded)."""
    if command and not (user in ADMINS and admin_ok):
        raise ValueError("only an admin can schedule a command (it runs a shell as the bot); make it a worker task instead")


def next_run(job: dict) -> float | None:
    s = job["sched"]
    if s["kind"] == "once":
        return None if job.get("last_run") else s["at"]
    if s["kind"] == "every":
        return (job.get("last_run") or job["created"]) + s["seconds"]
    t = datetime.now().replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(60 * 24 * 400):
        if cron_matches(s["expr"], t):
            return t.timestamp()
        t += timedelta(minutes=1)
    return None


SCRIPT_TIMEOUT = 300  # default seconds a script job may run
SCRIPT_FAILS = 3  # consecutive failed runs of a script job before the brain hears about it


class Scheduler:
    """Each run of a job starts a worker with its task, or (script jobs, `command` set) runs a shell command from the
    bot repo with no Claude at all: its stdout is posted to the conv, lines starting "BRAIN:" go to the brain instead."""

    def __init__(self, workers: Workers, brain: Brain):
        self.workers, self.brain = workers, brain
        self.state = JsonState("schedule", {})
        self.running: set[str] = set()  # script jobs running now (a slow run is never started twice)
        if "nightly-dream" not in self.state.data and OWNERS:  # built-in: dream — consolidate the day into memory
            self.state.data["nightly-dream"] = {
                "id": "nightly-dream", "name": "nightly dream", "when": "0 3 * * *", "sched": parse_when("0 3 * * *"),
                "conv": "", "for": sorted(OWNERS)[0], "mode": PERMISSION_MODE, "task": DREAM, "quiet": True,
                "enabled": True, "created": time.time(), "last_run": None, "last_worker": None, "runs": 0}
            self.state.save()
        # built-in script jobs (no Claude): the body line every 5 min, the idle check that starts proactive passes
        for jid, when, cmd, task in (
                ("health", "every 5m", "tools/health", "Your machine reported a problem. Look (tools/health --status, "
                 "top, journalctl) and fix what you can; tell your owner only if it needs a human (power, cooling)."),
                ("idle-reflect", "every 10m", "tools/idle-reflect", "A proactive pass (memory/proactive.md).")):
            if jid not in self.state.data and OWNERS:
                self.state.data[jid] = {
                    "id": jid, "name": jid, "when": when, "sched": parse_when(when), "conv": "", "for": sorted(OWNERS)[0],
                    "mode": PERMISSION_MODE, "task": task, "quiet": True, "enabled": True, "created": time.time(),
                    "last_run": None, "last_worker": None, "runs": 0, "command": cmd, "timeout": 120, "fails": 0}
                self.state.save()
        threading.Thread(target=self._loop, name="scheduler", daemon=True).start()

    def add(self, name: str, when: str, conv: str, user: str, mode: str, task: str, quiet: bool,
            command: str = "", timeout: int = SCRIPT_TIMEOUT, admin_ok: bool = False) -> dict:
        parse_conv(conv)  # scheduled jobs from the brain always post somewhere
        sched = parse_when(when)
        script_ok(user, admin_ok, command)
        if sched["kind"] == "once" and sched["at"] < time.time():
            raise ValueError("that time is in the past")
        job_id = f"{re.sub(r'[^a-z0-9-]+', '-', name.lower()).strip('-')[:30] or 'job'}-{secrets.token_hex(2)}"
        job = {"id": job_id, "name": name, "when": when, "sched": sched, "conv": conv, "for": user, "mode": mode,
               "task": task, "quiet": quiet, "enabled": True, "created": time.time(), "last_run": None, "last_worker": None,
               "runs": 0}
        if command:
            job.update(command=command, timeout=int(timeout), fails=0)
        with self.state.lock:
            self.state.data[job_id] = job
            self.state.save()
        return job

    def describe(self, j: dict) -> str:
        nxt = next_run(j) if j["enabled"] else None
        nxt_s = datetime.fromtimestamp(nxt).strftime("%a %b %d %H:%M") if nxt else "-"
        return (f"{j['id']} | {'on' if j['enabled'] else 'paused'} | {j['when']} | next {nxt_s} | conv={j['conv']} | "
                f"for <@{j['for']}> | {j['mode']}{' | quiet' if j['quiet'] else ''} | runs {j['runs']} | "
                + (f"script ({j['timeout']}s, {j['fails']} failed in a row): {j['command'][:150]!r} | " if j.get("command") else "")
                + f"{j['task'][:100]!r}")

    def list(self) -> str:
        return "\n".join(self.describe(j) for j in self.state.data.values()) or "no scheduled jobs"

    def set_enabled(self, job_id: str, on: bool) -> str:
        j = self._get(job_id)
        j["enabled"] = on
        self.state.save()
        return self.describe(j)

    def set_command(self, job_id: str, command: str, timeout: int | None, admin_ok: bool) -> str:
        """Make a job a script job (command), change its command or timeout, or make it a worker job again (command "")."""
        j = self._get(job_id)
        script_ok(j["for"], admin_ok, command)
        with self.state.lock:
            if command:
                j.update(command=command, timeout=int(timeout or j.get("timeout") or SCRIPT_TIMEOUT), fails=0)
            else:
                for k in ("command", "timeout", "fails"):
                    j.pop(k, None)
            self.state.save()
        return self.describe(j)

    def remove(self, job_id: str) -> str:
        self._get(job_id)
        with self.state.lock:
            self.state.data.pop(job_id)
            self.state.save()
        return f"removed {job_id}"

    def _get(self, job_id: str) -> dict:
        if job_id not in self.state.data:
            raise ValueError(f"no scheduled job {job_id!r} (see `schedule list`)")
        return self.state.data[job_id]

    def run(self, job_id: str) -> str:
        j = self._get(job_id)
        if j.get("command") and job_id in self.running:
            return "still running its previous run; skipped"
        with self.state.lock:
            j["last_run"], j["runs"] = time.time(), j["runs"] + 1
            if j["sched"]["kind"] == "once":
                j["enabled"] = False
            self.state.save()
        if j.get("command"):
            self.running.add(job_id)
            threading.Thread(target=self._script, args=(j,), name=f"schedule-{job_id}", daemon=True).start()
            return "running its command"
        rec = self.workers.start(f"{j['id']}-{datetime.now():%m%d-%H%M}", j["conv"], j["for"], j["mode"],
                                 f"(Scheduled job {j['id']}: {j['when']})\n{j['task']}", quiet=j["quiet"], origin=f"schedule:{j['id']}")
        with self.state.lock:
            j["last_worker"] = rec["name"]
            self.state.save()
        return f"started worker {rec['name']}"

    def _script(self, j: dict) -> None:
        try:
            p = subprocess.Popen(["/bin/bash", "-c", j["command"]], cwd=HERE, env=CLEAN_ENV, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
            try:
                out, err = p.communicate(timeout=j["timeout"])
                code = p.returncode
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)  # its children too
                out, err = p.communicate()
                code, err = "timeout", f"timed out after {j['timeout']}s\n{err}"
        except Exception as e:
            out, err, code = "", repr(e), "error"
        finally:
            self.running.discard(j["id"])
        out = (out or "").strip()
        with self.state.lock:
            j["last_exit"] = code
            j["fails"] = 0 if code == 0 else j.get("fails", 0) + 1
            fails = j["fails"]
            self.state.save()
        if code != 0:
            tail = ((err or "").strip() or out)[-600:]
            print(f"[schedule] {j['id']} exited {code} ({fails} in a row): {tail}")
            if fails == SCRIPT_FAILS:
                self.brain.deliver(f"[schedule {j['id']} failing | conv={j['conv']} | for <@{j['for']}>] Its command failed "
                                   f"{fails} runs in a row (last: exit {code}). Last output:\n{tail}\n"
                                   f"Command: {j['command'][:300]}\n(Fix it, pause it, or tell the person if it matters; "
                                   f"else {NO_REPLY}.)")
            return
        brain = "\n".join(line[len("BRAIN:"):].strip() for line in out.splitlines() if line.startswith("BRAIN:"))
        post = "\n".join(line for line in out.splitlines() if not line.startswith("BRAIN:")).strip()
        if brain:
            journal(f"schedule {j['id']} -> brain: {brain[:300]}")
            self.brain.deliver(f"[schedule {j['id']} | conv={j['conv']} | for <@{j['for']}> | {j['when']}]\n{brain[:4000]}\n"
                               f"[system: printed by this job's command. The job's task (what to do about it, e.g. as a "
                               f"worker): {j['task'][:2000]}]")
        if post:
            print(f"[schedule] {j['id']} posted: {post[:200]}")
            if j["conv"]:
                self.workers.slack.post(j["conv"], post[:4000])
            else:
                journal(f"schedule {j['id']}: {post[:300]}")

    def _loop(self) -> None:
        last_minute = None
        while True:
            time.sleep(15)
            now = datetime.now()
            minute = now.strftime("%Y%m%d%H%M")
            for j in list(self.state.data.values()):
                if not j["enabled"]:
                    continue
                s = j["sched"]
                due = (s["kind"] == "cron" and minute != last_minute and cron_matches(s["expr"], now.replace(second=0, microsecond=0))
                       and (not j["last_run"] or datetime.fromtimestamp(j["last_run"]).strftime("%Y%m%d%H%M") != minute)) \
                    or (s["kind"] in ("every", "once") and (nr := next_run(j)) is not None and time.time() >= nr)
                if due:
                    try:
                        print(f"[schedule] {j['id']}: {self.run(j['id'])}")
                    except Exception as e:
                        print(f"[schedule] {j['id']} failed to start: {e!r}")
                        self.brain.deliver(f"[schedule {j['id']} failed to start | conv={j['conv']}] {e}")
            last_minute = minute


# ---------------------------------------------------------------- control API (used by tools/worker and tools/schedule)
class _Done(Exception):
    pass


class Api:
    def __init__(self, brain: Brain, workers: Workers, scheduler: Scheduler, convs: Convs):
        self.brain, self.workers, self.scheduler, self.convs = brain, workers, scheduler, convs

    def mode(self, caller: tuple[str, str], conv: str, user: str) -> tuple[str, str]:
        """Permission for work the caller requests on behalf of `user`: never more than the caller itself has."""
        if not (re.fullmatch(r"U[A-Z0-9]+", user or "") or channels.is_platform_user(user or "")):
            raise ValueError("--for must be the user id of the person who asked (like U… for Slack, or the user= value in a "
                             "non-Slack message header)")
        if caller[0] == "worker":
            parent = self.workers.state.data[caller[1]]
            # (when both modes are the same, e.g. bypassPermissions in .env, that alone doesn't make it read-only)
            if parent["mode"] == OTHERS_PERMISSION_MODE != PERMISSION_MODE:
                return OTHERS_PERMISSION_MODE, "requested by a read-only worker"
            return (parent["mode"], "") if user == parent["for"] else self.convs.mode_for_request(conv, user)
        return self.convs.mode_for_request(conv, user)

    def handle(self, caller: tuple[str, str], cmd: str, a: dict) -> str:
        w, s = self.workers, self.scheduler
        if cmd == "worker.start":
            if not self.convs.known(a["conv"]):
                raise ValueError(f"unknown conversation {a['conv']!r}: use the conv= value from a message header")
            mode, why = self.mode(caller, a["conv"], a["for"])
            rec = w.start(a.get("name") or "task", a["conv"], a["for"], mode, a["task"], bool(a.get("quiet")),
                          a.get("continue_of"), origin=caller[0] if caller[0] == "brain" else f"worker:{caller[1]}",
                          max_minutes=a.get("max_minutes"), machine=a.get("machine"))
            return (f"started worker {rec['name']} ({mode}{', on ' + rec['machine'] if rec.get('machine') else ''}{'; downgraded: ' + why if why else ''}) for {rec['asker']} "
                    f"in {rec['conv']}" + (f". Note: {rec['note']}" if rec.get("note") else ""))
        if cmd == "slack.say":  # remote workers' aql-say: only into that worker's own conversation
            if caller[0] != "worker":
                raise PermissionError("slack.say is for remote workers")
            rec = self.workers.state.data[caller[1]]
            if not rec["conv"] or not (a.get("text") or "").strip():
                raise ValueError("nothing to post, or this worker has no conversation")
            slackio.post(rec["conv"], f"`{rec['name']}` {a['text'].strip()}")
            return f"posted to {rec['conv']}"
        if cmd == "machines":
            return remote.describe() or "no other machines (machines.json is empty or missing)"
        if cmd == "worker.list":
            return w.list(bool(a.get("all")))
        if cmd == "worker.show":
            return w.show(a["name"])
        if cmd == "worker.send":
            return w.send(a["name"], a["text"])
        if cmd == "worker.stop":
            return w.stop(a["name"])
        if cmd == "schedule.add":
            if not self.convs.known(a["conv"]):
                raise ValueError(f"unknown conversation {a['conv']!r}: use the conv= value from a message header")
            mode, why = self.mode(caller, a["conv"], a["for"])
            job = s.add(a.get("name") or "job", a["when"], a["conv"], a["for"], mode, a["task"], bool(a.get("quiet")),
                        (a.get("command") or "").strip(), int(a.get("timeout") or SCRIPT_TIMEOUT), admin_ok=not why)
            return f"scheduled: {s.describe(job)}" + (f" (downgraded: {why})" if why else "")
        if cmd == "schedule.list":
            return s.list()
        if cmd == "schedule.remove":
            return s.remove(a["id"])
        if cmd == "schedule.pause":
            return s.set_enabled(a["id"], False)
        if cmd == "schedule.resume":
            return s.set_enabled(a["id"], True)
        if cmd == "schedule.command":
            j = s._get(a["id"])
            admin_ok = j["mode"] == PERMISSION_MODE and bool(j["conv"]) and not self.mode(caller, j["conv"], j["for"])[1]
            return s.set_command(a["id"], (a.get("command") or "").strip(), a.get("timeout"), admin_ok)
        if cmd == "schedule.run":
            return s.run(a["id"])
        raise ValueError(f"unknown command {cmd}")

    def serve(self) -> None:
        api = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    caller = tokens.get(body.get("token", ""))
                    if not caller:
                        raise PermissionError("unknown AGENT_TOKEN (only works inside the bot's brain or workers)")
                    out, ok = api.handle(caller, body["cmd"], body.get("args", {})), True
                except _Done:
                    pass
                except Exception as e:
                    out, ok = f"error: {e}", False
                data = json.dumps({"ok": ok, "text": out}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", API_PORT), H)
        threading.Thread(target=server.serve_forever, name="api", daemon=True).start()
        print(f"[api] listening on {API_URL}")


def conv_from_env() -> str | None:
    ch = os.environ.get("SLACK_CHANNEL")
    return conv_id(ch, os.environ.get("SLACK_THREAD_TS") or None) if ch else None
