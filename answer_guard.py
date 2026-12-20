"""Is a worker's final text a real answer, or filler like "Waiting for that notification."? (Dec 16-17: three such
non-answers were posted into people's DMs and had to be deleted.) Pure, so tests/answer_guard_e2e.py checks it."""

import re

MAX_LEN = 120  # a non-answer is short; anything longer is treated as a real answer
NUDGE = ("[system] Your last turn ended with a non-answer (\"{text}\"), so it was not posted. Don't end your turn to "
         "wait; wait in the foreground (≤10 min per call) and continue until your closing answer.")

_FILLER = re.compile(
    r"^(?:ok(?:ay)?[,.!]?\s+|now\s+|still\s+|just\s+|i'?m\s+|i\s+am\s+)*"
    r"(?:waiting|monitoring|watching|standing\s+by|holding|polling|checking\s+back|will\s+report\s+back)\b"
    r"|\b(?:i'?ll|i\s+will|will)\s+(?:wait|keep\s+(?:waiting|watching|monitoring)|report\s+back|check\s+back|"
    r"post\s+(?:once|when)|update\s+(?:you\s+)?(?:once|when)|let\s+(?:you|u)\s+know\s+(?:once|when))\b",
    re.I)
# "waiting on Tim's yes" / "waiting for <@U…>" names who owns the next step: that is a closing answer, not filler.
_OWNER = re.compile(r"(?i:waiting\s+(?:on|for))\s+(?:<@|[A-Z][a-z])|\?")


def is_non_answer(text: str | None) -> bool:
    t = (text or "").strip()
    return 0 < len(t) <= MAX_LEN and bool(_FILLER.search(t)) and not _OWNER.search(t)
