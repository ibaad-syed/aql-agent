"""Shadow mode for the reply-or-skip habit: watch a small local model's REPLY / NO_REPLY call on every incoming
message and compare it with what the brain really did. It has no effect on replies.

Off unless SHADOW_MODEL (an Ollama model name) is set in .env. Per message a background thread asks the model, runs a
rule checker, and appends one metadata line to state/shadow.jsonl (no message text); at the end of a brain turn
the bot logs, per conversation that spoke, whether the brain posted. tools/shadow-report joins the two.
Every failure is swallowed (logged to stdout); nothing here can delay or change a reply.
"""

import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

# (no import of common: the report tool and the tests run without Slack tokens; the bot has loaded .env already)
STATE_DIR = Path(os.environ.get("AGENT_STATE_DIR") or Path(__file__).resolve().parent / "state")
LOG = STATE_DIR / "shadow.jsonl"
MIN_FREE_MB = 1500  # skip the model call below this much available RAM
TIMEOUT = 10  # seconds the model call may take
# The system prompt the model was trained with (zero-shot, one line); the user turn is "[DM with X] X: text".
SYSTEM = "Decide if this Slack message needs a reply from AQL. Output NO_REPLY, or REPLY: followed by a one-line answer."
_lock = threading.Lock()  # one model call at a time
_log_lock = threading.Lock()


def model() -> str:
    return os.environ.get("SHADOW_MODEL", "").strip()


def enabled() -> bool:
    return bool(model())


def _append(row: dict) -> None:
    with _log_lock, open(LOG, "a") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")


def free_mb() -> float:
    try:
        with open("/proc/meminfo") as f:
            for ln in f:
                if ln.startswith("MemAvailable"):
                    return int(ln.split()[1]) / 1024
    except (OSError, ValueError):
        pass
    return 1e9  # unknown (not Linux): don't block


# ---- the rule checker -------------------------------------------------------------------------------------------
_ACK = re.compile(r"^(?:(?:ok(?:ay)?|k|kk|sure|thanks?|thank you|thx|ty|cheers|great|nice|cool|perfect|awesome|lol|haha+|"
                  r"lgtm|got it|noted|sounds good|will do|np|no problem|yes|yep|yeah|nope|right|good|done|"
                  r"makes sense|all good|👍|🙏|✅)[\s.!,]*)+$", re.I)
_REQUEST = re.compile(r"\b(can|could|would|will) you\b|\bplease\b|\bpls\b|^(check|run|send|show|tell|find|make|add|fix|"
                      r"open|look|list|update|remind|schedule|write|create|delete|stop|start|restart|post|read|summari[sz]e|"
                      r"what|how|why|when|where|who|which|is|are|do|does|did|any)\b", re.I)


def check(text: str, venue: str, mentioned: bool, other_mentions: bool) -> str:
    """REPLY / NO_REPLY / UNSURE, derived from the input alone (venue: dm | channel | thread; mentioned = @-mentions
    the bot; other_mentions = it @-mentions someone else)."""
    t = re.sub(r"<@[^>]+>|@\w+", " ", text or "").strip()
    t = re.sub(r"\s+", " ", t)
    if not t:
        return "UNSURE"
    if _ACK.match(t):
        return "NO_REPLY"
    asks = "?" in t or bool(_REQUEST.search(t))
    if venue == "dm":
        return "REPLY" if asks else "UNSURE"
    if mentioned:
        return "REPLY" if asks else "UNSURE"
    if other_mentions:  # addressed to someone else
        return "NO_REPLY"
    return "UNSURE"  # unmentioned in a channel/thread: could be for the bot or for the others


# ---- the model --------------------------------------------------------------------------------------------------
def ask_model(text: str, where: str, sender: str) -> tuple[str | None, float, str | None]:
    """-> (REPLY | NO_REPLY | None, seconds, skip/error reason)."""
    t0 = time.time()
    if free_mb() < MIN_FREE_MB:
        return None, 0.0, "low_ram"
    user = f"[{where}] {sender}: {text[:600]}"
    body = json.dumps({"model": model(), "stream": False, "keep_alive": "10m",
                       "options": {"temperature": 0, "num_predict": 6, "num_ctx": 1024},
                       "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}).encode()
    req = urllib.request.Request(os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434") + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with _lock:
        out = json.load(urllib.request.urlopen(req, timeout=TIMEOUT))["message"]["content"].strip().upper()
    dt = time.time() - t0
    if dt > TIMEOUT:
        return None, dt, "slow"
    if out.startswith("NO_REPLY"):
        return "NO_REPLY", dt, None
    if out.startswith("REPLY"):
        return "REPLY", dt, None
    return None, dt, "unparsed"


def _run(conv, venue, sender_kind, text, where, sender, mentioned, other_mentions, ts) -> None:
    try:
        verdict = check(text, venue, mentioned, other_mentions)
        dec, dt, why = None, 0.0, None
        try:
            dec, dt, why = ask_model(text, where, sender)
        except Exception as e:
            why = f"error:{type(e).__name__}"
            print(f"[shadow] model call failed: {e!r}")
        _append({"kind": "pred", "ts": ts, "conv": conv, "venue": venue, "sender": sender_kind, "model": dec,
                 "checker": verdict, "latency": round(dt, 2), "skip": why})
    except Exception as e:
        print(f"[shadow] failed: {e!r}")


def observe(conv: str, venue: str, sender_kind: str, text: str, where: str, sender: str, mentioned: bool = False,
            other_mentions: bool = False) -> None:
    """Called for each message handed to the brain. Returns at once; the work runs in a daemon thread. The text only
    goes to the local model and the checker, never to the log."""
    if not enabled():
        return
    try:
        threading.Thread(target=_run, name="shadow", daemon=True,
                         args=(conv, venue, sender_kind, text, where, sender, mentioned, other_mentions, time.time())).start()
    except Exception as e:
        print(f"[shadow] could not start: {e!r}")


def turn_end(convs, posted: dict) -> None:
    """Called when a brain turn ends. posted: conv -> whether the brain's answer reached that conversation."""
    if not enabled():
        return
    try:
        now = time.time()
        for conv in convs:
            _append({"kind": "turn", "ts": now, "conv": conv, "posted": bool(posted.get(conv))})
    except Exception as e:
        print(f"[shadow] turn log failed: {e!r}")


# ---- the join (used by tools/shadow-report) ---------------------------------------------------------------------
def read_log(path=None, since: float = 0) -> list[dict]:
    rows = []
    try:
        with open(path or LOG) as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if r.get("ts", 0) >= since:
                    rows.append(r)
    except OSError:
        pass
    return rows


def join(rows: list[dict]) -> list[dict]:
    """Each prediction gets the first later turn-end of its conv (what the brain did for it). Predictions with no
    turn after them are dropped (still pending, or the turn never ended)."""
    turns: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("kind") == "turn":
            turns.setdefault(r["conv"], []).append(r)
    for v in turns.values():
        v.sort(key=lambda r: r["ts"])
    out = []
    for r in rows:
        if r.get("kind") != "pred":
            continue
        t = next((t for t in turns.get(r["conv"], []) if t["ts"] >= r["ts"]), None)
        if t:
            out.append({**r, "actual": "REPLY" if t["posted"] else "NO_REPLY"})
    return out


def summarize(joined: list[dict]) -> dict:
    n = len(joined)
    m = [r for r in joined if r.get("model")]
    agree = sum(r["model"] == r["actual"] for r in m)
    s = {"n": n, "with_model": len(m), "agree": agree,
         "false_replies": sum(r["model"] == "REPLY" and r["actual"] == "NO_REPLY" for r in m),
         "missed_replies": sum(r["model"] == "NO_REPLY" and r["actual"] == "REPLY" for r in m),
         "unsure": sum(r["checker"] == "UNSURE" for r in joined),
         "checker_decided": 0, "checker_right": 0, "saved": 0, "checker_agrees_model": 0}
    for r in joined:
        if r["checker"] != "UNSURE":
            s["checker_decided"] += 1
            s["checker_right"] += r["checker"] == r["actual"]
    for r in m:
        s["checker_agrees_model"] += r["checker"] == r["model"]
        # the checker would have saved a wrong model answer: it said the other thing, or it escalated
        if r["model"] != r["actual"] and r["checker"] != r["model"]:
            s["saved"] += 1
    return s
