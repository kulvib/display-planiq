"""Bounded Shout out correlation, independent of media and file traffic.

A legacy agent cannot identify its response. If a legacy request times out,
do not reuse its channel for another shout until that response is consumed.
New agents must echo the server-generated request ID. No message text is
retained here or included in the acknowledgment.
"""
from dataclasses import dataclass
import re
import uuid

TIMEOUT_SECONDS = 10.0


def valid_request_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


@dataclass(frozen=True)
class ShoutRequest:
    channel: object
    browser_id: str | None
    agent_id: str
    correlated: bool
    deadline: float
    duration: int = 8

    @classmethod
    def create(cls, channel, browser_id, correlated, now, duration=8):
        return cls(channel, browser_id, uuid.uuid4().hex, correlated, now + TIMEOUT_SECONDS, duration)

    def completion_matches(self, channel, message, now, mapped_at):
        # The agent starts its dwell timer before the server sees readiness.
        # Allow receipt/transport latency, but never accept after the bound.
        return (self.correlated and channel is self.channel
                and message.get("shout_request_id") == self.agent_id
                and type(message.get("duration")) is int
                and message["duration"] == self.duration
                and self.deadline - TIMEOUT_SECONDS + self.duration <= now
                and mapped_at <= now <= mapped_at + self.duration + 10)

    def can_replace(self, channel, now):
        return channel is not self.channel or (self.correlated and now >= self.deadline)

    def consume(self, channel, message, now):
        """Return (consumed, forward); expired matching responses only drain."""
        if channel is not self.channel or type(message.get("ok")) is not bool:
            return False, False
        received = message.get("shout_request_id")
        if self.correlated:
            if received != self.agent_id:
                return False, False
        elif received is not None and received != self.agent_id:
            return False, False
        return True, now < self.deadline

    def reply(self, ok, message, *, mapped=False):
        result = {"type": "shout_result", "ok": ok, "message": message,
                  "mapped_fullscreen": mapped}
        if self.browser_id is not None:
            result["request_id"] = self.browser_id
        return result
