"""Run: python3 tests/test_channels.py  (no Slack tokens, network or WhatsApp account needed)."""
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["AGENT_STATE_DIR"] = tempfile.mkdtemp()
os.environ.setdefault("SLACK_BOT_TOKEN", "xoxb-test")
os.environ.setdefault("SLACK_APP_TOKEN", "xapp-test")
os.environ["ADMIN_USER_IDS"] = "UADMIN1"
os.environ["ALLOWED_USER_IDS"] = "UADMIN1"
for k in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET"):
    os.environ.pop(k, None)

import channels  # noqa: E402
from channels import identities, whatsapp  # noqa: E402
from channels.router import Router  # noqa: E402
import common  # noqa: E402

# .env (if present) wins over the environment: pin the permission sets in place instead (shared set objects)
common.ADMINS.clear(); common.ADMINS.add("UADMIN1")
common.ALLOWED.clear(); common.ALLOWED.add("UADMIN1")
SECRET = "s3cret"
PAYLOAD = {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
    "messaging_product": "whatsapp", "metadata": {"phone_number_id": "111"},
    "contacts": [{"profile": {"name": "Alice"}, "wa_id": "4915123456789"}],
    "messages": [{"from": "4915123456789", "id": "wamid.A", "timestamp": "1767000000", "type": "text", "text": {"body": "hi there"}}]}}]}]}
STATUS = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.X", "status": "delivered"}]}}]}]}
IMAGE = {"entry": [{"changes": [{"value": {"contacts": [], "messages": [
    {"from": "4915123456789", "id": "wamid.I", "timestamp": "1767000001", "type": "image",
     "image": {"id": "M1", "mime_type": "image/jpeg", "caption": "look"}}]}}]}]}


def sign(body: bytes, secret=SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def make_wa() -> whatsapp.WhatsApp:
    os.environ.update(WHATSAPP_TOKEN="tok", WHATSAPP_PHONE_NUMBER_ID="111", WHATSAPP_VERIFY_TOKEN="vt", WHATSAPP_APP_SECRET=SECRET)
    return whatsapp.WhatsApp()


class FakeBrain:
    def __init__(self): self.got = []
    def deliver(self, text, conv, human=False): self.got.append((text, conv))


class FakeConvs:
    def __init__(self): self.heard_calls = []
    def heard(self, conv, user, ts, kind, name):
        self.heard_calls.append((conv, user, kind)); return True


class FakeWorkers:
    def stop_conv(self, conv): return []


class Conv(unittest.TestCase):
    def test_parse_conv(self):
        self.assertEqual(common.parse_conv("wa:+4915123456789"), ("wa:+4915123456789", None))
        self.assertEqual(common.parse_conv("C123/1796141145.438979"), ("C123", "1796141145.438979"))
        self.assertEqual(common.parse_conv("D0AGUE2EC65"), ("D0AGUE2EC65", None))
        with self.assertRaises(ValueError):
            common.parse_conv("c123")
        with self.assertRaises(ValueError):
            common.parse_conv("wa:+49/17.1")

    def test_foreign(self):
        self.assertTrue(channels.is_foreign("wa:+49"))
        self.assertFalse(channels.is_foreign("C123"))
        self.assertFalse(channels.is_foreign("C123/1.2"))
        self.assertTrue(channels.is_platform_user("wa:+49"))
        self.assertFalse(channels.is_platform_user("U123"))

    def test_disabled_without_env(self):
        for k in ("WHATSAPP_TOKEN",):
            os.environ.pop(k, None)
        channels._instances.clear()
        self.assertIsNone(channels.get("wa"))
        with self.assertRaises(ValueError):
            channels.send("wa:+49", "x")


class Identity(unittest.TestCase):
    def setUp(self):
        identities.PATH.write_text(json.dumps({"alice": ["slack:UADMIN1", "wa:+49 151-23456789"], "bob": ["WA:+14155550123"]}))
        identities._cache = (-1.0, {})

    def test_resolve(self):
        self.assertEqual(identities.resolve("wa:+4915123456789"), ("UADMIN1", "alice"))
        self.assertEqual(identities.resolve("wa:14155550123"), ("wa:+14155550123", "bob"))
        self.assertEqual(identities.resolve("wa:+999"), ("wa:+999", None))

    def test_bad_file(self):
        identities.PATH.write_text("{nope")
        identities._cache = (-1.0, {})
        self.assertEqual(identities.resolve("wa:+4915123456789"), ("wa:+4915123456789", None))


class Webhook(unittest.TestCase):
    def test_parse(self):
        m = whatsapp.parse_webhook(PAYLOAD)
        self.assertEqual((m[0].conv, m[0].user, m[0].text, m[0].name, m[0].msg_id), ("wa:+4915123456789",) * 2 + ("hi there", "Alice", "wamid.A"))
        self.assertEqual(whatsapp.parse_webhook(STATUS), [])
        i = whatsapp.parse_webhook(IMAGE)[0]
        self.assertEqual((i.text, i.media[0]["id"]), ("look", "M1"))

    def test_signature(self):
        body = json.dumps(PAYLOAD).encode()
        self.assertTrue(whatsapp.verify_signature(body, sign(body), SECRET))
        self.assertFalse(whatsapp.verify_signature(body, sign(body, "other"), SECRET))
        self.assertFalse(whatsapp.verify_signature(body, "", SECRET))
        self.assertFalse(whatsapp.verify_signature(body, sign(body), ""))

    def test_post_and_get(self):
        wa, got = make_wa(), []
        body = json.dumps(PAYLOAD).encode()
        self.assertEqual(wa.handle_post(body, "sha256=bad", got.append), 403)
        self.assertEqual(wa.handle_post(b"{", sign(b"{"), got.append), 400)
        self.assertEqual(wa.handle_post(body, sign(body), got.append), 200)
        import time; time.sleep(0.2)
        self.assertEqual(len(got), 1)
        self.assertEqual(wa.handle_get("hub.mode=subscribe&hub.verify_token=vt&hub.challenge=123"), (200, b"123"))
        self.assertEqual(wa.handle_get("hub.mode=subscribe&hub.verify_token=no&hub.challenge=123")[0], 403)

    def test_enabled_needs_all(self):
        make_wa()
        os.environ.pop("WHATSAPP_APP_SECRET")
        self.assertFalse(whatsapp.WhatsApp().enabled())

    def test_format(self):
        self.assertEqual(whatsapp.to_whatsapp("## Hi\n**bold** and [x](https://a.b)\n- item"), "*Hi*\n*bold* and x (https://a.b)\n• item")
        self.assertEqual(whatsapp.to_whatsapp("```\n**keep**\n```"), "```\n**keep**\n```")

    def test_send(self):
        wa, calls = make_wa(), []
        wa._call = lambda path, body, ct="application/json": calls.append((path, json.loads(body) if ct == "application/json" else body)) or {"id": "MID"}
        os.environ["AGENT_STATE_DIR"] = os.environ["AGENT_STATE_DIR"]
        wa.post("wa:+4915123456789", "**hello**")
        self.assertEqual(calls[0][0], "111/messages")
        self.assertEqual(calls[0][1]["to"], "4915123456789")
        self.assertEqual(calls[0][1]["text"]["body"], "*hello*")
        calls.clear()
        wa.post("wa:+4915123456789", "x" * 9000)
        self.assertEqual(len(calls), 3)
        f = Path(tempfile.mkdtemp()) / "a.png"
        f.write_bytes(b"png")
        calls.clear()
        wa.post("wa:+4915123456789", "cap", [str(f)])
        self.assertEqual(calls[0][0], "111/media")
        self.assertEqual(calls[1][1]["type"], "image")
        self.assertEqual(calls[1][1]["image"]["caption"], "cap")
        with self.assertRaises(FileNotFoundError):
            wa.post("wa:+4915123456789", "", ["/nope"])
        with self.assertRaises(ValueError):
            wa.post("wa:+4915123456789", " ")


class Routing(unittest.TestCase):
    def setUp(self):
        self.wa = make_wa()
        self.wa.mark_seen = lambda m: None
        self.brain, self.convs = FakeBrain(), FakeConvs()
        self.seen = set()
        self.router = Router(self.brain, self.convs, FakeWorkers(), lambda k: not (k in self.seen or self.seen.add(k)))
        identities.PATH.write_text(json.dumps({"alice": ["slack:UADMIN1", "wa:+4915123456789"]}))
        identities._cache = (-1.0, {})

    def msg(self, **kw):
        return whatsapp.parse_webhook(PAYLOAD)[0].__class__(**{**dict(channel="whatsapp", conv="wa:+4915123456789", user="wa:+4915123456789",
                                                                      text="hi", msg_id="m1"), **kw})

    def test_mapped_admin(self):
        self.router.handle(self.wa, self.msg())
        text, conv = self.brain.got[0]
        self.assertEqual(conv, "wa:+4915123456789")
        self.assertIn("[whatsapp conv=wa:+4915123456789 | whatsapp DM | from alice (admin) | user=UADMIN1 |", text)
        self.assertEqual(self.convs.heard_calls[0], ("wa:+4915123456789", "UADMIN1", "im"))

    def test_unknown_read_only(self):
        self.router.handle(self.wa, self.msg(conv="wa:+999", user="wa:+999", msg_id="m2"))
        text, _ = self.brain.got[0]
        self.assertIn("(read-only)", text)
        self.assertIn("user=wa:+999", text)
        self.assertIn("unknown number", text)

    def test_no_admin_commands_from_chat(self):
        self.router.handle(self.wa, self.msg(text="grant <@UBAD>", msg_id="m3"))
        self.assertEqual(len(self.brain.got), 1)  # went to the brain as plain text, nothing granted
        self.assertNotIn("UBAD", common.ADMINS)

    def test_dedup(self):
        self.router.handle(self.wa, self.msg())
        self.router.handle(self.wa, self.msg())
        self.assertEqual(len(self.brain.got), 1)

    def test_ignore_mode_and_rate_limit(self):
        import channels.router as r
        old = (r.UNKNOWN, r.UNKNOWN_PER_HOUR)
        try:
            r.UNKNOWN = "ignore"
            self.router.handle(self.wa, self.msg(user="wa:+888", conv="wa:+888", msg_id="a"))
            self.assertEqual(self.brain.got, [])
            r.UNKNOWN, r.UNKNOWN_PER_HOUR = "readonly", 2
            for i in range(4):
                self.router.handle(self.wa, self.msg(user="wa:+777", conv="wa:+777", msg_id=f"b{i}"))
            self.assertEqual(len(self.brain.got), 2)
        finally:
            r.UNKNOWN, r.UNKNOWN_PER_HOUR = old


if __name__ == "__main__":
    unittest.main()
