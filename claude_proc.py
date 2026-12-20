"""A long-lived `claude -p` in stream-json mode: messages sent mid-turn are folded into the running turn
(seen at the next tool boundary), and interrupt() stops the current turn without ending the session."""

import json
import os
import signal
import subprocess
import threading
import time
from collections import deque
from typing import Callable

from common import CLAUDE_BIN, CLEAN_ENV, claude_auth_env


def session_exists(sid: str) -> bool:
    """Claude Code keeps each session as ~/.claude/projects/<cwd slug>/<id>.jsonl; resuming a missing one fails."""
    from pathlib import Path
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    return any(root.glob(f"*/{sid}.jsonl"))


class ClaudeProc:
    def __init__(self, label: str, args: list[str], cwd: str, env: dict[str, str],
                 on_result: Callable[[str, bool, bool], None], on_exit: Callable[[int], None] | None = None,
                 resume: str | None = None, session_id: str | None = None, auth: bool = True,
                 wrap: Callable[[list[str]], list[str]] | None = None, first_line: str | None = None):
        """wrap: turns claude's arguments into the argv to run (remote.py: the same session over ssh, on another
        computer, signed in there; its session files live there, so the local resume check is skipped)."""
        self.label = label
        self.first_line = first_line  # written before any message (remote.py: the sign-in token for the far shell)
        self.auth = auth and wrap is None  # False: env carries its own endpoint/key (the local model), so no Claude token
        self.cmd = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", *args]
        if resume and wrap is None and not session_exists(resume):  # saved but never written (a crash before the first turn)
            resume, session_id = None, resume
        if resume:
            self.cmd += ["--resume", resume]
        elif session_id:  # fixed id up front, so a crash before the first answer is still resumable
            self.cmd += ["--session-id", session_id]
            resume = session_id
        self.cmd = wrap(self.cmd) if wrap else [CLAUDE_BIN, *self.cmd]
        self.cwd, self.env = cwd, {**CLEAN_ENV, **env}
        self.on_result, self.on_exit = on_result, on_exit
        self.session_id: str | None = resume
        self.busy = False
        self.bg_tasks: list[str] = []  # background shell tasks still running (the agent gets a new turn when they end)
        self.turn_started = 0.0
        self.activity: deque[str] = deque(maxlen=40)  # recent tool calls / text, for `worker show`
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        # Own process group so stop() also ends whatever the agent launched (dev servers, ffmpeg, Chrome helpers).
        self.proc = subprocess.Popen(self.cmd, cwd=self.cwd, env={**self.env, **(claude_auth_env() if self.auth else {})}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
        if self.first_line is not None:
            self.proc.stdin.write(self.first_line + "\n")
            self.proc.stdin.flush()
        threading.Thread(target=self._read, name=f"{self.label}-out", daemon=True).start()
        threading.Thread(target=self._drain_stderr, name=f"{self.label}-err", daemon=True).start()

    def _write(self, obj: dict) -> None:
        with self.lock:
            if not self.alive():
                raise RuntimeError(f"{self.label} is not running")
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()

    def send(self, text: str) -> None:
        if not self.busy:
            self.turn_started = time.time()
        self.busy = True
        self._write({"type": "user", "message": {"role": "user", "content": text}})

    def interrupt(self) -> None:
        if self.alive() and self.busy:
            self._write({"type": "control_request", "request_id": f"int-{time.time()}", "request": {"subtype": "interrupt"}})

    def close(self, grace: float = 10) -> None:
        """End the session: close stdin (it exits once idle), then kill the whole process group if it lingers."""
        if not self.proc:
            return
        try:
            with self.lock:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self.kill()

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except Exception:
                    pass

    def _note(self, line: str) -> None:
        self.activity.append(f"{time.strftime('%H:%M:%S')} {line}")

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = ev.get("type")
            if kind == "system" and ev.get("subtype") == "background_tasks_changed":
                self.bg_tasks = [t.get("description") or t.get("task_id", "?") for t in ev.get("tasks", [])]
                self._note(f"background tasks: {', '.join(self.bg_tasks) or 'none'}")
            elif kind == "system" and ev.get("subtype") == "init":
                self.session_id = ev.get("session_id") or self.session_id
                if not self.busy:
                    self.turn_started = time.time()
                self.busy = True
            elif kind == "assistant":
                for c in ev.get("message", {}).get("content", []):
                    if c.get("type") == "text" and c.get("text", "").strip():
                        self._note("said: " + c["text"].strip().replace("\n", " ")[:200])
                    elif c.get("type") == "tool_use":
                        inp = c.get("input", {})
                        detail = inp.get("command") or inp.get("file_path") or inp.get("url") or inp.get("pattern") or inp.get("description") or ""
                        self._note(f"{c.get('name')}: {str(detail).replace(chr(10), ' ')[:160]}")
            elif kind == "result":
                self.session_id = ev.get("session_id") or self.session_id
                self.busy = False
                result = ev.get("result") or ""
                is_error = bool(ev.get("is_error")) or ev.get("subtype") not in (None, "success")
                self._note(f"turn ended ({ev.get('subtype')}, {ev.get('duration_ms', 0) // 1000}s)")
                try:
                    self.on_result(result, is_error, bool(self.bg_tasks))
                except Exception as e:  # a callback bug must never kill the reader
                    print(f"[{self.label}] on_result failed: {e!r}")
        code = self.proc.wait()
        self.busy = False
        print(f"[{self.label}] exited with code {code}")
        if self.on_exit:
            try:
                self.on_exit(code)
            except Exception as e:
                print(f"[{self.label}] on_exit failed: {e!r}")

    def _drain_stderr(self) -> None:
        for line in self.proc.stderr:
            line = line.rstrip()
            if line:
                print(f"[{self.label} stderr] {line[:500]}")
