"""Data shapes. Everything stored in graph state is a plain dict (model_dump),
so checkpoints stay JSON-serializable and readable across code versions."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class MetricRef(BaseModel):
    """A CloudWatch metric (taken from an alarm's Trigger, or configured)."""

    namespace: str
    name: str
    dimensions: dict[str, str] = Field(default_factory=dict)
    statistic: str = "Average"
    period: int = 60


class Alert(BaseModel):
    id: str
    title: str
    source: Literal["cloudwatch", "grafana", "generic"] = "generic"
    severity: str = "unknown"
    service: str | None = None
    description: str = ""
    started_at: datetime
    labels: dict[str, str] = Field(default_factory=dict)
    metric: MetricRef | None = None
    url: str | None = None


class LogLine(BaseModel):
    timestamp: str
    message: str
    stream: str | None = None


class LogEvidence(BaseModel):
    provider: str
    query: str
    window_start: datetime
    window_end: datetime
    lines: list[LogLine] = Field(default_factory=list)
    error: str | None = None


class MetricSeries(BaseModel):
    label: str
    query: str
    points: list[tuple[str, float]] = Field(default_factory=list)  # (iso timestamp, value)

    def stats(self) -> dict[str, float]:
        vals = [v for _, v in self.points]
        if not vals:
            return {}
        return {"min": min(vals), "max": max(vals), "mean": sum(vals) / len(vals), "last": vals[-1]}


class MetricEvidence(BaseModel):
    provider: str
    window_start: datetime
    window_end: datetime
    series: list[MetricSeries] = Field(default_factory=list)
    error: str | None = None


# ---- Claude structured outputs ------------------------------------------------


class Hypothesis(BaseModel):
    summary: str = Field(description="One or two sentences: what is happening, for a busy on-call engineer.")
    likely_root_cause: str = Field(description="The single most likely root cause, stated concretely.")
    confidence: Literal["low", "medium", "high"]
    supporting_evidence: list[str] = Field(description="Specific log lines or metric movements that support the hypothesis.")
    contradicting_evidence: list[str] = Field(description="Evidence that does not fit, or gaps in the data.")
    alternative_causes: list[str]
    next_checks: list[str] = Field(description="Concrete checks a human should run to confirm or rule out the cause.")
    suggested_mitigations: list[str]
    questions_for_humans: list[str] = Field(description="Things only a human can answer, e.g. recent deploys or config changes.")


class ReplyDecision(BaseModel):
    intent: Literal["resolve", "investigate", "answer"] = Field(
        description=(
            "resolve: the human says the incident is fixed, a false alarm, or to stop. "
            "investigate: the human gave new information or asked to look at something, so evidence "
            "should be gathered again and the hypothesis revised. "
            "answer: a question that can be answered from what is already known."
        )
    )
    message: str = Field(description="Reply to post in the Slack thread (for answer/resolve), or a short note on what will be re-checked (for investigate).")
    log_filter: str = Field(
        description="For investigate only: a short case-insensitive substring/regex to focus the next log search on (e.g. 'payments-db' or 'OOMKilled'). Empty string if none."
    )
