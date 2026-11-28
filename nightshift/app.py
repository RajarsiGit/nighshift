"""Responder: wires settings, sources, Claude, Slack and persistence into the graph,
and exposes start / resume / status for the web server and the CLI."""

from __future__ import annotations

import logging
import threading
from collections import defaultdict

from langgraph.types import Command

from .config import Settings
from .graph import Deps, build_graph
from .llm import Analyst, ClaudeAnalyst
from .models import Alert
from .notify import ConsoleNotifier, Notifier, SlackNotifier
from .persistence import ThreadIndex, make_checkpointer
from .sources import make_source, provider_for

log = logging.getLogger(__name__)


class Responder:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        analyst: Analyst | None = None,
        notifier: Notifier | None = None,
        source_for=None,
        checkpointer=None,
    ):
        self.settings = s = settings or Settings.from_env()
        self._closers = []
        if checkpointer is None:
            checkpointer, close = make_checkpointer(s.checkpoint_url)
            self._closers.append(close)
        self.index = ThreadIndex(s.checkpoint_url)
        self._closers.append(self.index.close)

        if notifier is None:
            notifier = SlackNotifier(s.slack_bot_token, s.slack_channel) if s.slack_bot_token else ConsoleNotifier()
        if analyst is None:
            analyst = ClaudeAnalyst(model=s.model, analysis_effort=s.analysis_effort, triage_effort=s.triage_effort)
        sources: dict[str, object] = {}
        if source_for is None:

            def source_for(alert: Alert):
                name = provider_for(alert, s)
                if name not in sources:
                    sources[name] = make_source(name, s)
                return sources[name]

        self.graph = build_graph(
            Deps(settings=s, analyst=analyst, notifier=notifier, source_for=source_for, on_thread=self._on_thread),
            checkpointer=checkpointer,
        )
        # Serialises runs of the same incident within this process. With several server
        # processes, route each incident to one worker or add a DB advisory lock.
        self._locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)

    def _on_thread(self, channel: str, ts: str, incident_id: str) -> None:
        self.index.put(channel, ts, incident_id)

    @staticmethod
    def _config(incident_id: str) -> dict:
        return {"configurable": {"thread_id": incident_id}}

    def start(self, alert: Alert) -> dict:
        cfg = self._config(alert.id)
        with self._locks[alert.id]:
            if self.graph.get_state(cfg).values:
                log.info("incident %s already exists; ignoring duplicate alert", alert.id)
                return self.status(alert.id)
            self.graph.invoke(
                {"incident_id": alert.id, "alert": alert.model_dump(mode="json"), "round": 0, "status": "investigating"},
                cfg,
            )
        return self.status(alert.id)

    def resume(self, incident_id: str, text: str, user: str = "unknown") -> dict:
        cfg = self._config(incident_id)
        with self._locks[incident_id]:
            snap = self.graph.get_state(cfg)
            if not snap.values:
                raise KeyError(f"no such incident: {incident_id}")
            if not snap.interrupts:
                log.info("incident %s is not waiting for a reply (next=%s)", incident_id, snap.next)
                return self.status(incident_id)
            self.graph.invoke(Command(resume={"text": text, "user": user}), cfg)
        return self.status(incident_id)

    def incident_for_thread(self, channel: str, thread_ts: str) -> str | None:
        return self.index.get(channel, thread_ts)

    def status(self, incident_id: str) -> dict:
        snap = self.graph.get_state(self._config(incident_id))
        v = snap.values
        if not v:
            raise KeyError(f"no such incident: {incident_id}")
        return {
            "incident_id": incident_id,
            "status": v.get("status"),
            "waiting_for_human": bool(snap.interrupts),
            "round": v.get("round", 0),
            "title": v.get("alert", {}).get("title"),
            "hypothesis": v.get("hypothesis"),
            "slack": v.get("slack"),
            "notes": v.get("notes", []),
        }

    def close(self) -> None:
        for c in reversed(self._closers):
            c()
