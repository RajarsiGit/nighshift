"""HTTP entry points.

POST /alerts         CloudWatch (SNS) / Grafana / generic alert webhooks -> start an incident
POST /slack/events   Slack Events API -> a reply in an incident thread resumes the graph
GET  /incidents/{id} current state of an incident
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from slack_sdk.signature import SignatureVerifier

from .app import Responder
from .normalize import is_sns_subscription, normalize

log = logging.getLogger("nightshift.server")


@asynccontextmanager
async def lifespan(app: FastAPI):
    owned = getattr(app.state, "responder", None) is None  # tests may inject one
    if owned:
        app.state.responder = Responder()
    yield
    if owned:
        app.state.responder.close()


app = FastAPI(title="nightshift", lifespan=lifespan)


def _responder(request: Request) -> Responder:
    return request.app.state.responder


def _check_webhook_token(request: Request) -> None:
    expected = os.environ.get("NIGHTSHIFT_WEBHOOK_TOKEN", "")
    if not expected:
        return
    got = request.headers.get("x-nightshift-token") or request.query_params.get("token", "")
    if not hmac.compare_digest(got, expected):
        raise HTTPException(401, "bad webhook token")


def _run_safely(fn, *args):
    try:
        fn(*args)
    except Exception:
        log.exception("background run failed: %s%s", getattr(fn, "__name__", fn), args[:1])


@app.post("/alerts", status_code=202)
async def alerts(request: Request, background: BackgroundTasks):
    _check_webhook_token(request)
    body = await request.body()
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(400, "body must be JSON")

    if is_sns_subscription(payload):
        url = payload.get("SubscribeURL", "")
        host = urlparse(url).hostname or ""
        if url.startswith("https://") and host.endswith(".amazonaws.com"):
            httpx.get(url, timeout=10).raise_for_status()
            return {"subscribed": True}
        raise HTTPException(400, "unexpected SubscribeURL")

    responder = _responder(request)
    started = []
    for alert in normalize(payload):
        background.add_task(_run_safely, responder.start, alert)
        started.append(alert.id)
    return {"incidents": started}


@app.post("/slack/events")
async def slack_events(request: Request, background: BackgroundTasks):
    responder = _responder(request)
    secret = responder.settings.slack_signing_secret
    if not secret:
        raise HTTPException(503, "SLACK_SIGNING_SECRET is not configured")
    body = await request.body()
    if not SignatureVerifier(secret).is_valid(
        body, request.headers.get("x-slack-request-timestamp", ""), request.headers.get("x-slack-signature", "")
    ):
        raise HTTPException(401, "bad slack signature")

    payload = json.loads(body)
    if payload.get("type") == "url_verification":
        return {"challenge": payload["challenge"]}
    if request.headers.get("x-slack-retry-num"):
        return {"ok": True}  # we already acked the original delivery; don't resume twice

    ev = payload.get("event") or {}
    if ev.get("type") not in ("message", "app_mention") or ev.get("subtype") or ev.get("bot_id"):
        return {"ok": True}
    thread_ts, channel = ev.get("thread_ts"), ev.get("channel")
    if not thread_ts or thread_ts == ev.get("ts"):
        return {"ok": True}  # not a threaded reply
    incident_id = responder.incident_for_thread(channel, thread_ts)
    if incident_id:
        # Slack wants an ack within 3s; the resumed run (Claude + data sources) takes longer.
        background.add_task(_run_safely, responder.resume, incident_id, ev.get("text", ""), ev.get("user", "unknown"))
    return {"ok": True}


@app.get("/incidents/{incident_id}")
def incident(incident_id: str, request: Request):
    try:
        return _responder(request).status(incident_id)
    except KeyError:
        raise HTTPException(404, "no such incident")
