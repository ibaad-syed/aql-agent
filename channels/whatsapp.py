"""WhatsApp Cloud API (Meta's official API). Off unless WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID,
WHATSAPP_VERIFY_TOKEN and WHATSAPP_APP_SECRET are set. See README "WhatsApp".

Inbound: Meta POSTs JSON to /whatsapp on a small HTTP server bound to 127.0.0.1 (WHATSAPP_WEBHOOK_PORT), reached
from the internet through Tailscale Funnel. Every POST is checked against X-Hub-Signature-256 (HMAC-SHA256 of the raw
body with the app secret). Outbound: Graph API messages (text, and files via a media upload first).
"""

import hashlib
import hmac
import json
import mimetypes
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from common import FILES_DIR

from .base import Channel, Msg
from .identities import norm_key

GRAPH = "https://graph.facebook.com"


def verify_signature(body: bytes, header: str, secret: str) -> bool:
    if not secret or not header.startswith("sha256="):
        return False
    want = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, header[len("sha256="):])


def to_whatsapp(text: str) -> str:
    """GitHub markdown -> WhatsApp: **b** -> *b*, # heading -> *heading*, [t](u) -> t (u), bullets -> •. Code blocks kept."""
    out, in_code = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            out.append(line)
            continue
        if not in_code:
            line = re.sub(r"^(\s*)#{1,6}\s+(.+?)\s*$", lambda m: f"{m.group(1)}*{m.group(2).strip('*')}*", line)
            line = re.sub(r"^(\s*)[-*]\s+", lambda m: m.group(1) + "• ", line)
            line = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"*{m.group(1) or m.group(2)}*", line)
            line = re.sub(r"(?<!!)\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", line)
        out.append(line)
    return "\n".join(out)


def parse_webhook(payload: dict) -> list[Msg]:
    """Meta's webhook JSON -> Msgs (text and media; statuses and unsupported types are skipped)."""
    msgs = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            v = change.get("value", {})
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name", "") for c in v.get("contacts", [])}
            for m in v.get("messages", []):
                sender = norm_key("wa:" + str(m.get("from", "")))
                if not sender:
                    continue
                kind = m.get("type", "")
                text, media = "", []
                if kind == "text":
                    text = (m.get("text") or {}).get("body", "")
                elif kind in ("image", "document", "audio", "video", "sticker"):
                    d = m.get(kind) or {}
                    text = d.get("caption", "")
                    media.append({"id": d.get("id", ""), "mime": d.get("mime_type", ""), "filename": d.get("filename", ""),
                                  "kind": kind})
                elif kind == "button":
                    text = (m.get("button") or {}).get("text", "")
                elif kind == "interactive":
                    i = m.get("interactive") or {}
                    text = ((i.get("button_reply") or i.get("list_reply")) or {}).get("title", "")
                elif kind == "location":
                    loc = m.get("location") or {}
                    text = f"(shared a location: {loc.get('latitude')},{loc.get('longitude')} {loc.get('name', '')})".strip()
                else:
                    text = f"(sent a {kind or 'message'} I can't read)"
                msgs.append(Msg(channel="whatsapp", conv=sender, user=sender, text=text,
                                ts=float(m.get("timestamp") or 0) or __import__("time").time(), msg_id=m.get("id", ""),
                                name=names.get(m.get("from", ""), ""), media=media))
    return msgs


class WhatsApp(Channel):
    name, prefix, max_len = "whatsapp", "wa", 4000

    def __init__(self):
        e = os.environ.get
        self.token = e("WHATSAPP_TOKEN", "")
        self.phone_id = e("WHATSAPP_PHONE_NUMBER_ID", "")
        self.verify_token = e("WHATSAPP_VERIFY_TOKEN", "")
        self.app_secret = e("WHATSAPP_APP_SECRET", "")
        self.port = int(e("WHATSAPP_WEBHOOK_PORT", "18791") or 18791)
        self.version = e("WHATSAPP_API_VERSION", "v21.0")
        self._server: ThreadingHTTPServer | None = None

    def enabled(self) -> bool:
        return all((self.token, self.phone_id, self.verify_token, self.app_secret))

    def fmt(self, text: str) -> str:
        return to_whatsapp(text)

    # ---- Graph API
    def _call(self, path: str, body: bytes, content_type: str = "application/json") -> dict:
        req = urllib.request.Request(f"{GRAPH}/{self.version}/{path}", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": content_type})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:  # Meta's error JSON says why (e.g. outside the 24 h window, no payment method)
            raise RuntimeError(f"WhatsApp API {e.code}: {e.read()[:300].decode('utf-8', 'replace')}") from None

    def _to(self, conv: str) -> str:
        return conv.split(":", 1)[1].lstrip("+")

    def send_text(self, conv: str, text: str) -> None:
        body = {"messaging_product": "whatsapp", "to": self._to(conv), "type": "text", "text": {"body": text, "preview_url": False}}
        self._call(f"{self.phone_id}/messages", json.dumps(body).encode())

    def upload_media(self, path: str) -> tuple[str, str]:
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="messaging_product"\r\n\r\nwhatsapp\r\n'.encode(),
                 f'--{boundary}\r\nContent-Disposition: form-data; name="type"\r\n\r\n{mime}\r\n'.encode(),
                 (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{Path(path).name}"\r\n'
                  f"Content-Type: {mime}\r\n\r\n").encode(), Path(path).read_bytes(), f"\r\n--{boundary}--\r\n".encode()]
        out = self._call(f"{self.phone_id}/media", b"".join(parts), f"multipart/form-data; boundary={boundary}")
        return out["id"], mime

    def send_file(self, conv: str, path: str, caption: str = "") -> None:
        media_id, mime = self.upload_media(path)
        kind = "image" if mime.startswith("image/") and mime != "image/gif" else "video" if mime.startswith("video/") else \
            "audio" if mime.startswith("audio/") else "document"
        obj: dict = {"id": media_id}
        if kind in ("image", "video", "document") and caption:
            obj["caption"] = caption[:1000]
        if kind == "document":
            obj["filename"] = Path(path).name
        body = {"messaging_product": "whatsapp", "to": self._to(conv), "type": kind, kind: obj}
        self._call(f"{self.phone_id}/messages", json.dumps(body).encode())

    def mark_seen(self, msg: Msg) -> None:
        """Blue ticks + typing dots (the Slack 👀). Best effort."""
        if not msg.msg_id:
            return
        body = {"messaging_product": "whatsapp", "status": "read", "message_id": msg.msg_id, "typing_indicator": {"type": "text"}}
        self._call(f"{self.phone_id}/messages", json.dumps(body).encode())

    def download(self, msg: Msg) -> list[str]:
        FILES_DIR.mkdir(exist_ok=True)
        paths = []
        for m in msg.media:
            if not m.get("id"):
                continue
            def get(url):
                return urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"}), timeout=60)
            with get(f"{GRAPH}/{self.version}/{urllib.parse.quote(m['id'])}") as r:
                info = json.loads(r.read())
            ext = mimetypes.guess_extension((info.get("mime_type") or m.get("mime") or "").split(";")[0]) or ""
            name = Path(m.get("filename") or f"{m['kind']}{ext}").name
            dest = FILES_DIR / f"wa-{m['id']}-{name}"
            with get(info["url"]) as r:
                dest.write_bytes(r.read())
            paths.append(str(dest))
        return paths

    # ---- inbound webhook
    def handle_get(self, query: str) -> tuple[int, bytes]:
        q = urllib.parse.parse_qs(query)
        ok = q.get("hub.mode") == ["subscribe"] and hmac.compare_digest(
            (q.get("hub.verify_token") or [""])[0].encode(), self.verify_token.encode())
        return (200, (q.get("hub.challenge") or [""])[0].encode()) if ok else (403, b"forbidden")

    def handle_post(self, body: bytes, signature: str, on_message) -> int:
        if not verify_signature(body, signature, self.app_secret):
            return 403
        try:
            msgs = parse_webhook(json.loads(body))
        except Exception as e:
            print(f"[whatsapp] bad webhook body: {e!r}")
            return 400
        for m in msgs:  # answer 200 quickly: Meta retries (and the router dedups by message id) if we're slow
            threading.Thread(target=self._safe, args=(on_message, m), name="wa-msg", daemon=True).start()
        return 200

    @staticmethod
    def _safe(on_message, m) -> None:
        try:
            on_message(m)
        except Exception as e:
            print(f"[whatsapp] failed to handle {m.msg_id}: {e!r}")

    def start(self, on_message) -> None:
        ch = self

        class H(BaseHTTPRequestHandler):
            def _reply(self, code, data=b""):
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                self._reply(*ch.handle_get(u.query)) if u.path == "/whatsapp" else self._reply(404)

            def do_POST(self):
                if urllib.parse.urlparse(self.path).path != "/whatsapp":
                    return self._reply(404)
                n = int(self.headers.get("Content-Length", 0))
                if n > 1_000_000:
                    return self._reply(413)
                self._reply(ch.handle_post(self.rfile.read(n), self.headers.get("X-Hub-Signature-256", ""), on_message))

            def log_message(self, *a):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self._server.serve_forever, name="whatsapp-webhook", daemon=True).start()
        print(f"[whatsapp] webhook listening on 127.0.0.1:{self.port}/whatsapp")
