"""Evidence sources: where logs and metrics come from."""

from __future__ import annotations

from ..config import Settings
from ..models import Alert
from .base import EvidenceSource


def provider_for(alert: Alert, settings: Settings) -> str:
    if settings.provider != "auto":
        return settings.provider
    if alert.source in ("cloudwatch", "grafana"):
        return alert.source
    return settings.default_provider


def make_source(name: str, settings: Settings) -> EvidenceSource:
    if name == "cloudwatch":
        from .cloudwatch import CloudWatchSource

        return CloudWatchSource(settings)
    if name == "grafana":
        from .grafana import GrafanaSource

        return GrafanaSource(settings)
    if name == "fake":
        from .fake import FakeSource

        return FakeSource()
    raise ValueError(f"unknown evidence provider: {name!r}")


__all__ = ["EvidenceSource", "make_source", "provider_for"]
