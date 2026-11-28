"""CloudWatch Logs Insights + CloudWatch metrics (GetMetricData)."""

from __future__ import annotations

import time
from datetime import datetime
from string import Template

import boto3

from ..config import Settings
from ..models import Alert, LogEvidence, LogLine, MetricEvidence, MetricRef, MetricSeries
from .base import safe_filter


class CloudWatchSource:
    name = "cloudwatch"

    def __init__(self, settings: Settings, session: boto3.Session | None = None):
        self.s = settings
        session = session or boto3.Session(region_name=settings.aws_region or None)
        self.logs = session.client("logs")
        self.cw = session.client("cloudwatch")

    # -- logs ------------------------------------------------------------------

    def _log_groups(self, alert: Alert) -> list[str]:
        subs = {"service": alert.service or ""} | alert.labels
        return [Template(g).safe_substitute(subs) for g in self.s.cw_log_groups]

    def fetch_logs(self, alert: Alert, start: datetime, end: datetime, log_filter: str = "") -> LogEvidence:
        query = self.s.cw_log_query
        if f := safe_filter(log_filter):
            query += f" | filter @message like /(?i){f}/"
        ev = LogEvidence(provider=self.name, query=query, window_start=start, window_end=end)
        groups = self._log_groups(alert)
        if not groups:
            ev.error = "CW_LOG_GROUPS is not configured"
            return ev
        try:
            qid = self.logs.start_query(
                logGroupNames=groups,
                startTime=int(start.timestamp()),
                endTime=int(end.timestamp()),
                queryString=query,
                limit=self.s.log_limit,
            )["queryId"]
            deadline = time.monotonic() + 60
            while True:
                res = self.logs.get_query_results(queryId=qid)
                if res["status"] in ("Complete", "Failed", "Cancelled", "Timeout"):
                    break
                if time.monotonic() > deadline:
                    self.logs.stop_query(queryId=qid)
                    ev.error = "Logs Insights query timed out after 60s"
                    return ev
                time.sleep(1)
            if res["status"] != "Complete":
                ev.error = f"Logs Insights query status: {res['status']}"
            for row in res.get("results", []):
                f = {c["field"]: c["value"] for c in row}
                ev.lines.append(LogLine(timestamp=f.get("@timestamp", ""), message=f.get("@message", ""), stream=f.get("@logStream")))
        except Exception as e:  # surface the failure to the model rather than crash the incident
            ev.error = f"{type(e).__name__}: {e}"
        return ev

    # -- metrics ---------------------------------------------------------------

    def _metrics(self, alert: Alert) -> list[MetricRef]:
        refs = [alert.metric] if alert.metric else []
        subs = {"service": alert.service or ""} | alert.labels
        for m in self.s.cw_extra_metrics:
            m = dict(m)
            m["dimensions"] = {k: Template(v).safe_substitute(subs) for k, v in m.get("dimensions", {}).items()}
            refs.append(MetricRef(**m))
        return refs

    def fetch_metrics(self, alert: Alert, start: datetime, end: datetime) -> MetricEvidence:
        ev = MetricEvidence(provider=self.name, window_start=start, window_end=end)
        refs = self._metrics(alert)
        if not refs:
            ev.error = "no metric on the alarm and CW_EXTRA_METRICS is empty"
            return ev
        queries = [
            {
                "Id": f"m{i}",
                "Label": f"{r.namespace}/{r.name} {r.statistic}",
                "MetricStat": {
                    "Metric": {
                        "Namespace": r.namespace,
                        "MetricName": r.name,
                        "Dimensions": [{"Name": k, "Value": v} for k, v in r.dimensions.items()],
                    },
                    "Period": r.period,
                    "Stat": r.statistic,
                },
            }
            for i, r in enumerate(refs)
        ]
        series = {q["Id"]: MetricSeries(label=q["Label"], query=str(q["MetricStat"])) for q in queries}
        try:
            kwargs = dict(MetricDataQueries=queries, StartTime=start, EndTime=end, ScanBy="TimestampAscending")
            while True:
                resp = self.cw.get_metric_data(**kwargs)
                for r in resp["MetricDataResults"]:
                    series[r["Id"]].points.extend((t.isoformat(), float(v)) for t, v in zip(r["Timestamps"], r["Values"]))
                if not resp.get("NextToken"):
                    break
                kwargs["NextToken"] = resp["NextToken"]
        except Exception as e:
            ev.error = f"{type(e).__name__}: {e}"
        ev.series = list(series.values())
        return ev
