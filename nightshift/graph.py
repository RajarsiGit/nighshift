"""The incident graph.

    START ─┬─> gather_logs ────┐
           └─> gather_metrics ─┴─> hypothesize ─> notify ─> await_human ─> triage ─> respond ─┐
                ^                                              ^                              │
                │                        investigate (new info)│ answer (question)            │ resolve
                └──────────────────────────────────────────────┴──────────────────────────────┴─> END

`await_human` calls `interrupt()`: the run stops, the checkpoint is written, and the process can
exit. A Slack reply later resumes the same thread_id (= incident id) with Command(resume=...).
"""

from __future__ import annotations

import logging
import operator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .config import Settings
from .llm import Analyst, render_evidence
from .models import Alert, Hypothesis, LogEvidence, MetricEvidence, ReplyDecision
from .notify import Notifier, format_hypothesis
from .sources import EvidenceSource

log = logging.getLogger(__name__)


class IncidentState(TypedDict, total=False):
    incident_id: str
    alert: dict
    logs: dict
    metrics: dict
    hypothesis: dict
    hypotheses: Annotated[list[dict], operator.add]  # every hypothesis posted, oldest first
    notes: Annotated[list[str], operator.add]  # what humans told us in the thread
    log_filter: str
    round: int
    slack: dict  # {"channel": ..., "thread_ts": ...}
    reply: dict  # last human reply: {"text": ..., "user": ...}
    decision: dict
    status: str  # investigating | awaiting_human | resolved


@dataclass
class Deps:
    settings: Settings
    analyst: Analyst
    notifier: Notifier
    source_for: Callable[[Alert], EvidenceSource]
    on_thread: Callable[[str, str, str], None] = lambda channel, ts, incident_id: None


def _window(alert: Alert, settings: Settings) -> tuple[datetime, datetime]:
    start = alert.started_at - timedelta(minutes=settings.lookback_minutes)
    end = min(datetime.now(timezone.utc), alert.started_at + timedelta(minutes=settings.lookback_minutes))
    return start, max(end, alert.started_at + timedelta(minutes=1))


def build_graph(deps: Deps, checkpointer=None):
    s = deps.settings

    def gather_logs(state: IncidentState):
        alert = Alert.model_validate(state["alert"])
        start, end = _window(alert, s)
        ev = deps.source_for(alert).fetch_logs(alert, start, end, state.get("log_filter", ""))
        return {"logs": ev.model_dump(mode="json")}

    def gather_metrics(state: IncidentState):
        alert = Alert.model_validate(state["alert"])
        start, end = _window(alert, s)
        ev = deps.source_for(alert).fetch_metrics(alert, start, end)
        return {"metrics": ev.model_dump(mode="json")}

    def hypothesize(state: IncidentState):
        alert = Alert.model_validate(state["alert"])
        logs = LogEvidence.model_validate(state["logs"])
        metrics = MetricEvidence.model_validate(state["metrics"])
        previous = [Hypothesis.model_validate(h) for h in state.get("hypotheses", [])]
        try:
            h = deps.analyst.hypothesize(alert, logs, metrics, state.get("notes", []), previous)
        except Exception as e:  # any failure (API, auth, refusal) -> degrade, never go silent
            # Never go silent during an incident: post the evidence counts and the failure.
            log.exception("hypothesis failed for %s", state["incident_id"])
            h = Hypothesis(
                summary=f"Automated analysis failed ({type(e).__name__}: {e}). Raw evidence was gathered; please triage manually.",
                likely_root_cause="unknown",
                confidence="low",
                supporting_evidence=[ln.message for ln in logs.lines[:3]],
                contradicting_evidence=[],
                alternative_causes=[],
                next_checks=[f"Logs query: {logs.query}"],
                suggested_mitigations=[],
                questions_for_humans=[],
            )
        d = h.model_dump(mode="json")
        return {"hypothesis": d, "hypotheses": [d], "status": "investigating"}

    def notify(state: IncidentState):
        alert = Alert.model_validate(state["alert"])
        text = format_hypothesis(
            alert,
            Hypothesis.model_validate(state["hypothesis"]),
            LogEvidence.model_validate(state["logs"]),
            MetricEvidence.model_validate(state["metrics"]),
            state["incident_id"],
            state.get("round", 0),
        )
        slack = state.get("slack") or {}
        channel, ts = deps.notifier.post(text, thread_ts=slack.get("thread_ts"))
        if not slack:
            slack = {"channel": channel, "thread_ts": ts}
            deps.on_thread(channel, ts, state["incident_id"])
        return {"slack": slack, "status": "awaiting_human"}

    def await_human(state: IncidentState):
        # Nothing before interrupt(): on resume this node re-runs from the top.
        reply = interrupt({"incident_id": state["incident_id"], "slack": state.get("slack"), "waiting_for": "human reply"})
        if isinstance(reply, str):
            reply = {"text": reply, "user": "unknown"}
        return {"reply": reply}

    def triage(state: IncidentState):
        reply = state["reply"]
        alert = Alert.model_validate(state["alert"])
        evidence = render_evidence(alert, LogEvidence.model_validate(state["logs"]), MetricEvidence.model_validate(state["metrics"]))
        try:
            d = deps.analyst.triage_reply(alert, Hypothesis.model_validate(state["hypothesis"]), reply["text"], evidence)
        except Exception as e:  # any failure (API, auth, refusal) -> degrade, never go silent
            log.exception("triage failed for %s", state["incident_id"])
            d = ReplyDecision(intent="answer", message=f"Sorry, I couldn't process that reply ({type(e).__name__}). Try again?", log_filter="")
        rnd = state.get("round", 0)
        if d.intent == "investigate" and rnd + 1 >= s.max_rounds:
            d = ReplyDecision(
                intent="answer",
                message=f"I've re-investigated {rnd + 1} times without converging; handing this to a human. Notes so far are in this thread.",
                log_filter="",
            )
        update: dict = {"decision": d.model_dump(), "notes": [f"{reply.get('user', 'unknown')}: {reply['text']}"]}
        if d.intent == "investigate":
            update |= {"log_filter": d.log_filter, "round": rnd + 1}
        return update

    def respond(state: IncidentState):
        d = ReplyDecision.model_validate(state["decision"])
        if d.message:
            deps.notifier.post(d.message, thread_ts=state["slack"]["thread_ts"])
        return {"status": "resolved" if d.intent == "resolve" else "investigating" if d.intent == "investigate" else "awaiting_human"}

    def route(state: IncidentState):
        intent = state["decision"]["intent"]
        if intent == "resolve":
            return END
        if intent == "investigate":
            return ["gather_logs", "gather_metrics"]
        return "await_human"

    g = StateGraph(IncidentState)
    for name, fn in [
        ("gather_logs", gather_logs),
        ("gather_metrics", gather_metrics),
        ("hypothesize", hypothesize),
        ("notify", notify),
        ("await_human", await_human),
        ("triage", triage),
        ("respond", respond),
    ]:
        g.add_node(name, fn)
    g.add_edge(START, "gather_logs")
    g.add_edge(START, "gather_metrics")
    g.add_edge(["gather_logs", "gather_metrics"], "hypothesize")
    g.add_edge("hypothesize", "notify")
    g.add_edge("notify", "await_human")
    g.add_edge("await_human", "triage")
    g.add_edge("triage", "respond")
    g.add_conditional_edges("respond", route, ["gather_logs", "gather_metrics", "await_human", END])
    return g.compile(checkpointer=checkpointer)
