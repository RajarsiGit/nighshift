"""Settings, read once from environment variables."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_json(name: str, default):
    raw = _env(name)
    return json.loads(raw) if raw else default


DEFAULT_PROM_QUERIES = {
    "5xx rate (req/s)": 'sum(rate(http_requests_total{service="$service",status=~"5.."}[5m]))',
    "request rate (req/s)": 'sum(rate(http_requests_total{service="$service"}[5m]))',
    "p99 latency (s)": 'histogram_quantile(0.99, sum by (le) (rate(http_request_duration_seconds_bucket{service="$service"}[5m])))',
}


@dataclass(frozen=True)
class Settings:
    # Which backend gathers evidence: "auto" picks from the alert source
    # (CloudWatch alarm -> cloudwatch, Grafana alert -> grafana, else default_provider).
    provider: str = "auto"
    default_provider: str = "fake"
    lookback_minutes: int = 30
    log_limit: int = 100
    max_rounds: int = 5

    # Persistence: sqlite file path, or a postgres:// URL (needs the [postgres] extra).
    checkpoint_url: str = "nightshift.db"

    # Claude
    model: str = "claude-opus-5-5"
    analysis_effort: str = "high"
    triage_effort: str = "low"

    # Slack (when no bot token is set, messages go to the console instead)
    slack_bot_token: str = ""
    slack_signing_secret: str = ""
    slack_channel: str = ""

    # CloudWatch
    aws_region: str = ""
    cw_log_groups: list[str] = field(default_factory=list)
    cw_log_query: str = (
        "fields @timestamp, @message, @logStream "
        "| filter @message like /(?i)(error|exception|timeout|fatal|panic)/ "
        "| sort @timestamp desc"
    )
    cw_extra_metrics: list[dict] = field(default_factory=list)

    # Grafana (Loki for logs, Prometheus for metrics, both via the datasource proxy)
    grafana_url: str = ""
    grafana_token: str = ""
    grafana_loki_uid: str = ""
    grafana_prom_uid: str = ""
    grafana_loki_query: str = '{service_name="$service"} |~ "(?i)(error|exception|timeout|fatal|panic)"'
    grafana_prom_queries: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PROM_QUERIES))

    @classmethod
    def from_env(cls) -> "Settings":
        d = cls()
        return cls(
            provider=_env("NIGHTSHIFT_PROVIDER", d.provider),
            default_provider=_env("NIGHTSHIFT_DEFAULT_PROVIDER", d.default_provider),
            lookback_minutes=int(_env("NIGHTSHIFT_LOOKBACK_MINUTES", str(d.lookback_minutes))),
            log_limit=int(_env("NIGHTSHIFT_LOG_LIMIT", str(d.log_limit))),
            max_rounds=int(_env("NIGHTSHIFT_MAX_ROUNDS", str(d.max_rounds))),
            checkpoint_url=_env("NIGHTSHIFT_CHECKPOINT_URL", d.checkpoint_url),
            model=_env("NIGHTSHIFT_MODEL", d.model),
            analysis_effort=_env("NIGHTSHIFT_ANALYSIS_EFFORT", d.analysis_effort),
            triage_effort=_env("NIGHTSHIFT_TRIAGE_EFFORT", d.triage_effort),
            slack_bot_token=_env("SLACK_BOT_TOKEN"),
            slack_signing_secret=_env("SLACK_SIGNING_SECRET"),
            slack_channel=_env("SLACK_CHANNEL"),
            aws_region=_env("AWS_REGION", _env("AWS_DEFAULT_REGION")),
            cw_log_groups=[g.strip() for g in _env("CW_LOG_GROUPS").split(",") if g.strip()],
            cw_log_query=_env("CW_LOG_QUERY", d.cw_log_query),
            cw_extra_metrics=_env_json("CW_EXTRA_METRICS", []),
            grafana_url=_env("GRAFANA_URL").rstrip("/"),
            grafana_token=_env("GRAFANA_TOKEN"),
            grafana_loki_uid=_env("GRAFANA_LOKI_UID"),
            grafana_prom_uid=_env("GRAFANA_PROM_UID"),
            grafana_loki_query=_env("GRAFANA_LOKI_QUERY", d.grafana_loki_query),
            grafana_prom_queries=_env_json("GRAFANA_PROM_QUERIES", dict(DEFAULT_PROM_QUERIES)),
        )
