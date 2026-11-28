from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from nightshift import server
from nightshift.models import ReplyDecision

from .test_graph import RecordingNotifier, ScriptedAnalyst, make

SECRET = "shh"
EXAMPLES = Path(__file__).parent.parent / "examples"


def _signed(body: dict) -> tuple[bytes, dict]:
    raw = json.dumps(body).encode()
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(SECRET.encode(), f"v0:{ts}:".encode() + raw, hashlib.sha256).hexdigest()
    return raw, {"x-slack-request-timestamp": ts, "x-slack-signature": sig, "content-type": "application/json"}


def test_alert_then_slack_reply_resumes(tmp_path):
    notifier = RecordingNotifier()
    analyst = ScriptedAnalyst([ReplyDecision(intent="resolve", message="ok, closing", log_filter="")])
    r = make(tmp_path, analyst, notifier)
    r.settings = replace(r.settings, slack_signing_secret=SECRET)
    server.app.state.responder = r
    try:
        with TestClient(server.app) as c:
            resp = c.post("/alerts", content=(EXAMPLES / "grafana_webhook.json").read_bytes())
            assert resp.status_code == 202
            [incident_id] = resp.json()["incidents"]
            st = c.get(f"/incidents/{incident_id}").json()
            assert st["waiting_for_human"]
            thread_ts = st["slack"]["thread_ts"]

            raw, headers = _signed({"type": "url_verification", "challenge": "abc"})
            assert c.post("/slack/events", content=raw, headers=headers).json() == {"challenge": "abc"}

            bad = dict(headers, **{"x-slack-signature": "v0=deadbeef"})
            assert c.post("/slack/events", content=raw, headers=bad).status_code == 401

            ev = {"type": "event_callback", "event": {"type": "message", "channel": "C123", "user": "U9",
                                                      "text": "fixed by rollback", "ts": "1700000099.000001", "thread_ts": thread_ts}}
            raw, headers = _signed(ev)
            assert c.post("/slack/events", content=raw, headers=headers).status_code == 200
            assert c.get(f"/incidents/{incident_id}").json()["status"] == "resolved"
            assert notifier.posts[-1] == (thread_ts, "ok, closing")
    finally:
        del server.app.state.responder
        r.close()
