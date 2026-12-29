"""Slack as adapter #1. Receiving is still bolt's event handlers in bot.py (unchanged: threads, 👀, files, catch-up);
sending is slackio.post. This class gives Slack the same face as the other adapters for code that wants one."""

from common import to_mrkdwn

from .base import Channel


class SlackChannel(Channel):
    name, prefix, max_len = "slack", "", 3500

    def enabled(self) -> bool:
        return True

    def fmt(self, text: str) -> str:
        return to_mrkdwn(text)

    def post(self, conv: str, text: str = "", files: list[str] | None = None) -> str:
        import slackio
        return slackio.post(conv, text, files)
