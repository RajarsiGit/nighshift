"""Checks the Claude request we send (offline: a mock transport answers)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import anthropic
import httpx2

from nightshift.llm import ClaudeAnalyst
from nightshift.models import Alert, Hypothesis
from nightshift.sources.fake import FakeSource


def test_hypothesis_request_shape():
    seen = {}
    h = Hypothesis(
        summary="s", likely_root_cause="c", confidence="high", supporting_evidence=[], contradicting_evidence=[],
        alternative_causes=[], next_checks=[], suggested_mitigations=[], questions_for_humans=[],
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = json.loads(request.content)
        seen["beta"] = request.headers.get("anthropic-beta")
        return httpx2.Response(
            200,
            json={
                "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": h.model_dump_json()}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 10},
            },
        )

    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    alert = Alert(id="inc-1", title="t", started_at=datetime(2026, 11, 28, 10, 15, tzinfo=timezone.utc), service="checkout")
    src = FakeSource()
    out = ClaudeAnalyst(client=client).hypothesize(
        alert, src.fetch_logs(alert, alert.started_at, alert.started_at), src.fetch_metrics(alert, alert.started_at, alert.started_at), [], []
    )
    assert out == h
    body = seen["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in seen["beta"]
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "timeout acquiring connection" in body["messages"][0]["content"]
