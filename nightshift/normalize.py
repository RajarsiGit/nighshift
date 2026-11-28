"""Turn incoming webhook payloads into Alert objects.

Supported shapes:
  * CloudWatch alarm via SNS (the SNS envelope, or the bare alarm JSON)
  * Grafana unified alerting webhook (one Alert per firing alert)
  * Generic JSON: {"title": ..., "service": ..., "severity": ..., "description": ..., "labels": {...}}
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from .models import Alert, MetricRef

_CW_STATS = {
    "AVERAGE": "Average",
    "SUM": "Sum",
    "MINIMUM": "Minimum",
    "MAXIMUM": "Maximum",
    "SAMPLECOUNT": "SampleCount",
}


def _parse_ts(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    value = value.replace("Z", "+00:00")
    # CloudWatch uses "+0000" without a colon
    if len(value) > 5 and value[-5] in "+-" and value[-3] != ":":
        value = value[:-2] + ":" + value[-2:]
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return datetime.now(timezone.utc)
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _alert_id(*parts: str) -> str:
    return "inc-" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def is_sns_subscription(payload: dict) -> bool:
    return payload.get("Type") == "SubscriptionConfirmation"


def from_cloudwatch(alarm: dict) -> list[Alert]:
    if alarm.get("NewStateValue") != "ALARM":
        return []  # OK / INSUFFICIENT_DATA transitions don't open incidents
    trig = alarm.get("Trigger") or {}
    dims = {d.get("name") or d.get("Name"): d.get("value") or d.get("Value") for d in trig.get("Dimensions", [])}
    metric = None
    if trig.get("MetricName") and trig.get("Namespace"):
        metric = MetricRef(
            namespace=trig["Namespace"],
            name=trig["MetricName"],
            dimensions=dims,
            statistic=_CW_STATS.get(str(trig.get("Statistic", "")).upper(), "Average"),
            period=int(trig.get("Period", 60)),
        )
    started = _parse_ts(alarm.get("StateChangeTime"))
    service = (
        dims.get("ServiceName")
        or dims.get("FunctionName")
        or dims.get("LoadBalancer")
        or dims.get("DBInstanceIdentifier")
        or next(iter(dims.values()), None)
    )
    return [
        Alert(
            id=_alert_id(alarm.get("AlarmArn", alarm.get("AlarmName", "")), started.isoformat()),
            title=alarm.get("AlarmName", "CloudWatch alarm"),
            source="cloudwatch",
            severity="critical",
            service=service,
            description="\n".join(filter(None, [alarm.get("AlarmDescription"), alarm.get("NewStateReason")])),
            started_at=started,
            labels={k: str(v) for k, v in dims.items()} | {"region": alarm.get("Region", "")},
            metric=metric,
        )
    ]


def from_grafana(payload: dict) -> list[Alert]:
    alerts = []
    for a in payload.get("alerts", []):
        if a.get("status", "firing") != "firing":
            continue
        labels = {k: str(v) for k, v in (a.get("labels") or {}).items()}
        ann = a.get("annotations") or {}
        started = _parse_ts(a.get("startsAt"))
        alerts.append(
            Alert(
                id=_alert_id(a.get("fingerprint") or json.dumps(labels, sort_keys=True), started.isoformat()),
                title=ann.get("summary") or labels.get("alertname") or payload.get("title", "Grafana alert"),
                source="grafana",
                severity=labels.get("severity", "unknown"),
                service=labels.get("service") or labels.get("service_name") or labels.get("job") or labels.get("app"),
                description=ann.get("description", "") + (f"\nValues: {a['valueString']}" if a.get("valueString") else ""),
                started_at=started,
                labels=labels,
                url=a.get("generatorURL") or a.get("panelURL"),
            )
        )
    return alerts


def from_generic(payload: dict) -> list[Alert]:
    started = _parse_ts(payload.get("started_at"))
    title = payload.get("title") or payload.get("name") or "Alert"
    return [
        Alert(
            id=payload.get("id") or _alert_id(title, str(payload.get("service")), started.isoformat()),
            title=title,
            source="generic",
            severity=payload.get("severity", "unknown"),
            service=payload.get("service"),
            description=payload.get("description", ""),
            started_at=started,
            labels={k: str(v) for k, v in (payload.get("labels") or {}).items()},
            url=payload.get("url"),
        )
    ]


def normalize(payload: dict) -> list[Alert]:
    if payload.get("Type") == "Notification" and "Message" in payload:  # SNS envelope
        try:
            return from_cloudwatch(json.loads(payload["Message"]))
        except (json.JSONDecodeError, TypeError):
            return from_generic({"title": payload.get("Subject"), "description": payload.get("Message")})
    if "AlarmName" in payload and "NewStateValue" in payload:
        return from_cloudwatch(payload)
    if isinstance(payload.get("alerts"), list):
        return from_grafana(payload)
    return from_generic(payload)
