"""Synthetic evidence for local demos and tests: a DB connection pool running dry
after a deploy. Lets you exercise the whole graph without AWS or Grafana."""

from __future__ import annotations

from datetime import datetime, timedelta

from ..models import Alert, LogEvidence, LogLine, MetricEvidence, MetricSeries


class FakeSource:
    name = "fake"

    def fetch_logs(self, alert: Alert, start: datetime, end: datetime, log_filter: str = "") -> LogEvidence:
        svc = alert.service or "checkout"
        t0 = alert.started_at
        lines = [
            (t0 - timedelta(minutes=12), "INFO deploy: rolled out checkout v2.31.0 (pool.max_size 50 -> 10)"),
            (t0 - timedelta(minutes=3), "WARN db: connection pool 9/10 in use, waiters=14"),
            (t0 - timedelta(minutes=2), "ERROR db: timeout acquiring connection after 5000ms (pool=primary)"),
            (t0 - timedelta(minutes=1), "ERROR http: POST /api/orders 503 upstream_timeout duration=5012ms"),
            (t0, "ERROR db: timeout acquiring connection after 5000ms (pool=primary)"),
            (t0 + timedelta(seconds=30), "ERROR http: POST /api/orders 503 upstream_timeout duration=5007ms"),
        ]
        if log_filter:
            lines = [ln for ln in lines if log_filter.lower() in ln[1].lower()] or lines
        return LogEvidence(
            provider=self.name,
            query=f"fake logs for {svc} filter={log_filter!r}",
            window_start=start,
            window_end=end,
            lines=[LogLine(timestamp=t.isoformat(), message=m, stream=f"{svc}-7d9f") for t, m in reversed(lines)],
        )

    def fetch_metrics(self, alert: Alert, start: datetime, end: datetime) -> MetricEvidence:
        t0 = alert.started_at
        mins = range(-20, 6)

        def series(label, fn):
            return MetricSeries(
                label=label,
                query="fake",
                points=[((t0 + timedelta(minutes=m)).isoformat(), fn(m)) for m in mins],
            )

        return MetricEvidence(
            provider=self.name,
            window_start=start,
            window_end=end,
            series=[
                series("5xx rate (req/s)", lambda m: 0.1 if m < -3 else 12.0 + m),
                series("p99 latency (s)", lambda m: 0.25 if m < -3 else 5.0),
                series("request rate (req/s)", lambda m: 120.0),
                series("db active connections", lambda m: 30.0 if m < -12 else 10.0),
            ],
        )
