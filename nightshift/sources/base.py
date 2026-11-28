from __future__ import annotations

import re
from datetime import datetime
from typing import Protocol

from ..models import Alert, LogEvidence, MetricEvidence


class EvidenceSource(Protocol):
    name: str

    def fetch_logs(self, alert: Alert, start: datetime, end: datetime, log_filter: str = "") -> LogEvidence: ...

    def fetch_metrics(self, alert: Alert, start: datetime, end: datetime) -> MetricEvidence: ...


def safe_filter(text: str) -> str:
    """Reduce a model-suggested log filter to characters that are safe inside
    a CloudWatch /regex/ or a LogQL string: no quotes, slashes or pipes."""
    return re.sub(r"[^A-Za-z0-9 _.:\-]", "", text)[:80].strip()
