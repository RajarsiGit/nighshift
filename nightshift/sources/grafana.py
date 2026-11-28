"""Grafana: Loki for logs, Prometheus for metrics, through Grafana's datasource proxy
(one service-account token covers both)."""

from __future__ import annotations

from datetime import datetime, timezone
from string import Template

import httpx

from ..config import Settings
from ..models import Alert, LogEvidence, LogLine, MetricEvidence, MetricSeries
from .base import safe_filter


class GrafanaSource:
    name = "grafana"

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.s = settings
        self.http = client or httpx.Client(
            base_url=settings.grafana_url,
            headers={"Authorization": f"Bearer {settings.grafana_token}"},
            timeout=30,
        )

    def _subs(self, alert: Alert) -> dict[str, str]:
        return {"service": alert.service or ""} | alert.labels

    def _proxy(self, uid: str, path: str) -> str:
        return f"/api/datasources/proxy/uid/{uid}{path}"

    def fetch_logs(self, alert: Alert, start: datetime, end: datetime, log_filter: str = "") -> LogEvidence:
        query = Template(self.s.grafana_loki_query).safe_substitute(self._subs(alert))
        if f := safe_filter(log_filter):
            query += f' |~ "(?i){f}"'
        ev = LogEvidence(provider=self.name, query=query, window_start=start, window_end=end)
        if not self.s.grafana_loki_uid:
            ev.error = "GRAFANA_LOKI_UID is not configured"
            return ev
        try:
            r = self.http.get(
                self._proxy(self.s.grafana_loki_uid, "/loki/api/v1/query_range"),
                params={
                    "query": query,
                    "start": int(start.timestamp() * 1e9),
                    "end": int(end.timestamp() * 1e9),
                    "limit": self.s.log_limit,
                    "direction": "backward",
                },
            )
            r.raise_for_status()
            rows = []
            for stream in r.json()["data"]["result"]:
                labels = stream.get("stream", {})
                src = labels.get("pod") or labels.get("instance") or labels.get("container")
                for ns, line in stream.get("values", []):
                    ts = datetime.fromtimestamp(int(ns) / 1e9, tz=timezone.utc).isoformat()
                    rows.append(LogLine(timestamp=ts, message=line, stream=src))
            ev.lines = sorted(rows, key=lambda x: x.timestamp, reverse=True)[: self.s.log_limit]
        except Exception as e:
            ev.error = f"{type(e).__name__}: {e}"
        return ev

    def fetch_metrics(self, alert: Alert, start: datetime, end: datetime) -> MetricEvidence:
        ev = MetricEvidence(provider=self.name, window_start=start, window_end=end)
        if not self.s.grafana_prom_uid:
            ev.error = "GRAFANA_PROM_UID is not configured"
            return ev
        step = max(15, int((end - start).total_seconds() // 120))  # ~120 points per series
        errors = []
        for label, tmpl in self.s.grafana_prom_queries.items():
            q = Template(tmpl).safe_substitute(self._subs(alert))
            series = MetricSeries(label=label, query=q)
            try:
                r = self.http.get(
                    self._proxy(self.s.grafana_prom_uid, "/api/v1/query_range"),
                    params={"query": q, "start": start.timestamp(), "end": end.timestamp(), "step": step},
                )
                r.raise_for_status()
                for result in r.json()["data"]["result"][:1]:  # queries are expected to aggregate to one series
                    for ts, val in result["values"]:
                        try:
                            series.points.append((datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(), float(val)))
                        except ValueError:
                            pass  # NaN / Inf strings
            except Exception as e:
                errors.append(f"{label}: {type(e).__name__}: {e}")
            ev.series.append(series)
        ev.error = "; ".join(errors) or None
        return ev
