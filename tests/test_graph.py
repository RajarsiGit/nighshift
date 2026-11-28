"""End-to-end graph tests with a scripted analyst, the fake evidence source and a
recording notifier. The key test restarts the Responder between pause and resume to
prove the incident survives a process restart via the SQLite checkpoint."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nightshift.app import Responder
from nightshift.config import Settings
from nightshift.models import Hypothesis, ReplyDecision
from nightshift.normalize import normalize
from nightshift.sources.fake import FakeSource

EXAMPLES = Path(__file__).parent.parent / "examples"


class ScriptedAnalyst:
    def __init__(self, decisions: list[ReplyDecision]):
        self.decisions = list(decisions)
        self.hypothesize_calls: list[dict] = []

    def hypothesize(self, alert, logs, metrics, notes, previous):
        self.hypothesize_calls.append({"notes": list(notes), "previous": len(previous), "log_filter_query": logs.query})
        return Hypothesis(
            summary=f"round {len(previous)}",
            likely_root_cause="DB pool shrunk to 10 in v2.31.0",
            confidence="medium",
            supporting_evidence=["pool 9/10 in use"],
            contradicting_evidence=[],
            alternative_causes=[],
            next_checks=["check pool metrics"],
            suggested_mitigations=["roll back v2.31.0"],
            questions_for_humans=["was v2.31.0 deployed at 10:03?"],
        )

    def triage_reply(self, alert, hypothesis, reply, evidence_text):
        return self.decisions.pop(0)


class RecordingNotifier:
    def __init__(self):
        self.posts: list[tuple[str | None, str]] = []

    def post(self, text, thread_ts=None):
        ts = f"1700000000.{len(self.posts):06d}"
        self.posts.append((thread_ts, text))
        return "C123", ts


def make(tmp_path, analyst, notifier, **kw):
    settings = Settings(checkpoint_url=str(tmp_path / "ns.db"), max_rounds=kw.pop("max_rounds", 5))
    fake = FakeSource()
    return Responder(settings, analyst=analyst, notifier=notifier, source_for=lambda a: fake)


def alert():
    return normalize(json.loads((EXAMPLES / "generic_alert.json").read_text()))[0]


def test_pause_restart_resume_investigate_then_resolve(tmp_path):
    notifier = RecordingNotifier()
    analyst = ScriptedAnalyst(
        [
            ReplyDecision(intent="investigate", message="Looking at the pool config.", log_filter="pool"),
            ReplyDecision(intent="resolve", message="Closing. Thanks!", log_filter=""),
        ]
    )
    a = alert()
    r1 = make(tmp_path, analyst, notifier)
    st = r1.start(a)
    assert st["waiting_for_human"] and st["status"] == "awaiting_human"
    assert len(notifier.posts) == 1 and notifier.posts[0][0] is None  # top-level summary
    thread_ts = st["slack"]["thread_ts"]
    assert r1.incident_for_thread("C123", thread_ts) == a.id
    r1.close()

    # New process: same db, fresh objects.
    r2 = make(tmp_path, analyst, notifier)
    st = r2.resume(a.id, "we shrank the pool in v2.31.0", user="U1")
    assert st["round"] == 1 and st["waiting_for_human"]
    assert analyst.hypothesize_calls[-1]["notes"] == ["U1: we shrank the pool in v2.31.0"]
    assert analyst.hypothesize_calls[-1]["previous"] == 1
    assert "pool" in analyst.hypothesize_calls[-1]["log_filter_query"]
    # ack + revised hypothesis, both in the thread
    assert [p[0] for p in notifier.posts[1:]] == [thread_ts, thread_ts]
    assert "Revised hypothesis" in notifier.posts[2][1]

    st = r2.resume(a.id, "rolled back, error rate is normal", user="U1")
    assert st["status"] == "resolved" and not st["waiting_for_human"]
    assert notifier.posts[-1] == (thread_ts, "Closing. Thanks!")

    # Replies after resolution are ignored, not crashes.
    assert r2.resume(a.id, "hello?")["status"] == "resolved"
    r2.close()


def test_answer_keeps_waiting(tmp_path):
    notifier = RecordingNotifier()
    analyst = ScriptedAnalyst([ReplyDecision(intent="answer", message="It started at 10:12.", log_filter="")])
    r = make(tmp_path, analyst, notifier)
    a = alert()
    r.start(a)
    st = r.resume(a.id, "when did it start?")
    assert st["waiting_for_human"] and st["round"] == 0
    assert len(analyst.hypothesize_calls) == 1
    r.close()


def test_duplicate_alert_is_ignored(tmp_path):
    notifier = RecordingNotifier()
    r = make(tmp_path, ScriptedAnalyst([]), notifier)
    a = alert()
    r.start(a)
    r.start(a)
    assert len(notifier.posts) == 1
    r.close()


def test_max_rounds_escalates(tmp_path):
    notifier = RecordingNotifier()
    analyst = ScriptedAnalyst([ReplyDecision(intent="investigate", message="again", log_filter="")] * 3)
    r = make(tmp_path, analyst, notifier, max_rounds=2)
    a = alert()
    r.start(a)
    assert r.resume(a.id, "look again")["round"] == 1
    st = r.resume(a.id, "look again")
    assert st["round"] == 1 and st["waiting_for_human"]
    assert "handing this to a human" in notifier.posts[-1][1]
    r.close()


@pytest.mark.parametrize(
    "name,source,service",
    [
        ("generic_alert.json", "generic", "checkout"),
        ("cloudwatch_sns.json", "cloudwatch", "app/checkout-alb/50dc6c495c0c9188"),
        ("grafana_webhook.json", "grafana", "checkout"),
    ],
)
def test_normalize_examples(name, source, service):
    [a] = normalize(json.loads((EXAMPLES / name).read_text()))
    assert a.source == source and a.service == service
    assert a.started_at.isoformat().startswith("2026-11-28T10:15:00")
    if source == "cloudwatch":
        assert a.metric and a.metric.statistic == "Sum" and a.metric.namespace == "AWS/ApplicationELB"


def test_cloudwatch_ok_transition_opens_nothing():
    assert normalize({"AlarmName": "x", "NewStateValue": "OK"}) == []
