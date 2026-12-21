"""Run: python3 tests/test_shadow.py  (no Slack tokens, Ollama or network needed)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["AGENT_STATE_DIR"] = tempfile.mkdtemp()
import shadow  # noqa: E402


class Checker(unittest.TestCase):
    def test_verdicts(self):
        c = shadow.check
        self.assertEqual(c("thanks!", "dm", False, False), "NO_REPLY")
        self.assertEqual(c("@AQL thanks", "channel", True, False), "NO_REPLY")
        self.assertEqual(c("ok sounds good", "thread", False, False), "NO_REPLY")
        self.assertEqual(c("how much RAM is free?", "dm", False, False), "REPLY")
        self.assertEqual(c("can you check the service", "dm", False, False), "REPLY")
        self.assertEqual(c("@AQL what's the temp?", "channel", True, False), "REPLY")
        self.assertEqual(c("<@U1> did you merge it?", "thread", False, True), "NO_REPLY")
        self.assertEqual(c("I think the build is slow", "dm", False, False), "UNSURE")
        self.assertEqual(c("anyone know how deploys work?", "channel", False, False), "UNSURE")
        self.assertEqual(c("", "dm", False, False), "UNSURE")


def fake():
    return [
        {"kind": "pred", "ts": 10, "conv": "A", "model": "REPLY", "checker": "REPLY"},
        {"kind": "turn", "ts": 12, "conv": "A", "posted": True},     # agree
        {"kind": "pred", "ts": 20, "conv": "B", "model": "REPLY", "checker": "NO_REPLY"},
        {"kind": "turn", "ts": 22, "conv": "B", "posted": False},    # false reply, checker saves
        {"kind": "pred", "ts": 30, "conv": "A", "model": "NO_REPLY", "checker": "UNSURE"},
        {"kind": "turn", "ts": 33, "conv": "A", "posted": True},     # missed reply, checker escalates -> saves
        {"kind": "pred", "ts": 40, "conv": "C", "model": None, "checker": "UNSURE", "skip": "low_ram"},
        {"kind": "turn", "ts": 41, "conv": "C", "posted": False},    # no model answer
        {"kind": "pred", "ts": 50, "conv": "D", "model": "REPLY", "checker": "UNSURE"},  # no turn: dropped
        {"kind": "turn", "ts": 5, "conv": "A", "posted": False},     # earlier turn must not match
    ]


class Join(unittest.TestCase):
    def test_join_and_summary(self):
        j = shadow.join(fake())
        self.assertEqual([(r["conv"], r["actual"]) for r in j], [("A", "REPLY"), ("B", "NO_REPLY"), ("A", "REPLY"), ("C", "NO_REPLY")])
        s = shadow.summarize(j)
        self.assertEqual((s["n"], s["with_model"], s["agree"]), (4, 3, 1))
        self.assertEqual((s["false_replies"], s["missed_replies"]), (1, 1))
        self.assertEqual(s["unsure"], 2)
        self.assertEqual((s["checker_decided"], s["checker_right"], s["saved"]), (2, 2, 2))

    def test_report_tool(self):
        p = Path(os.environ["AGENT_STATE_DIR"]) / "shadow.jsonl"
        now = __import__("time").time()
        p.write_text("\n".join(json.dumps({**r, "ts": now - 100 + r["ts"] / 100}) for r in fake()) + "\nnot json\n")
        out = subprocess.run([sys.executable, str(ROOT / "tools/shadow-report"), "7"], capture_output=True, text=True,
                             env={**os.environ}).stdout
        self.assertIn("agree 1/3", out)
        self.assertIn("saved 2 of 2", out)


class Off(unittest.TestCase):
    def test_disabled_writes_nothing(self):
        os.environ.pop("SHADOW_MODEL", None)
        shadow.observe("A", "dm", "admin", "hi?", "DM with X", "X")
        shadow.turn_end(["A"], {"A": True})
        self.assertFalse(shadow.LOG.exists() and shadow.LOG.read_text().count('"conv":"A"') > 0)

    def test_model_errors_are_swallowed(self):
        os.environ["SHADOW_MODEL"] = "nope"
        os.environ["OLLAMA_URL"] = "http://127.0.0.1:9"  # nothing listens
        shadow._run("E", "dm", "admin", "what time is it?", "DM with X", "X", False, False, 1.0)
        row = json.loads(shadow.LOG.read_text().strip().splitlines()[-1])
        self.assertIsNone(row["model"])
        self.assertEqual(row["checker"], "REPLY")
        self.assertTrue(row["skip"].startswith(("error", "low_ram")))
        self.assertNotIn("time", json.dumps(row))  # no message text in the log


if __name__ == "__main__":
    unittest.main()
