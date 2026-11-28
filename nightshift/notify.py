"""Slack output (with a console stand-in for local runs)."""

from __future__ import annotations

import time
from typing import Protocol

from slack_sdk import WebClient

from .models import Alert, Hypothesis, LogEvidence, MetricEvidence

_CONF = {"low": ":large_yellow_circle:", "medium": ":large_orange_circle:", "high": ":red_circle:"}


class Notifier(Protocol):
    def post(self, text: str, thread_ts: str | None = None) -> tuple[str, str]:
        """Post a message; return (channel, ts). With thread_ts, reply in that thread."""
        ...


class SlackNotifier:
    def __init__(self, token: str, channel: str):
        self.client = WebClient(token=token)
        self.channel = channel

    def post(self, text: str, thread_ts: str | None = None) -> tuple[str, str]:
        resp = self.client.chat_postMessage(
            channel=self.channel, text=text, thread_ts=thread_ts, unfurl_links=False, mrkdwn=True
        )
        return resp["channel"], resp["ts"]


class ConsoleNotifier:
    def __init__(self, channel: str = "console"):
        self.channel = channel

    def post(self, text: str, thread_ts: str | None = None) -> tuple[str, str]:
        ts = f"{time.time():.6f}"
        where = f"thread {thread_ts}" if thread_ts else "new message"
        print(f"\n----- [slack:{self.channel} {where} ts={ts}] -----\n{text}\n" + "-" * 40, flush=True)
        return self.channel, ts


def _bullets(items: list[str], limit: int = 5) -> str:
    return "\n".join(f"• {i}" for i in items[:limit]) or "• _none_"


def format_hypothesis(
    alert: Alert, h: Hypothesis, logs: LogEvidence, metrics: MetricEvidence, incident_id: str, round_: int
) -> str:
    head = f":rotating_light: *{alert.title}*" if round_ == 0 else f":arrows_counterclockwise: *Revised hypothesis (round {round_ + 1})*"
    meta = f"`{incident_id}` · severity *{alert.severity}*" + (f" · service *{alert.service}*" if alert.service else "")
    if alert.url and round_ == 0:
        meta += f" · <{alert.url}|alert>"
    gaps = [e for e in (logs.error, metrics.error) if e]
    out = [
        head,
        meta,
        "",
        f"*Summary:* {h.summary}",
        f"*Likely root cause* {_CONF.get(h.confidence, '')} _{h.confidence} confidence_: {h.likely_root_cause}",
        "",
        f"*Evidence*\n{_bullets(h.supporting_evidence)}",
        f"*Next checks*\n{_bullets(h.next_checks)}",
        f"*Suggested mitigations*\n{_bullets(h.suggested_mitigations, 3)}",
    ]
    if h.questions_for_humans:
        out.append(f"*Questions for you*\n{_bullets(h.questions_for_humans, 3)}")
    if gaps:
        out.append(":warning: _Data gaps:_ " + "; ".join(gaps))
    out.append(
        f"_Evidence: {len(logs.lines)} log lines from {logs.provider}, {len(metrics.series)} metric series. "
        "Reply in this thread with new info, a question, or `resolved`._"
    )
    return "\n".join(out)
