"""Alert sources: one package per source, each with its intake and action adapter."""

from incimesh.core.models import AlertType

METRIC_ALERT_TYPES: dict[str, AlertType] = {
    "error_rate": "error_rate",
    "latency_p99": "latency",
    "throttles": "saturation",
    "concurrent_executions": "saturation",
}
"""The kind of alert a metric's alert is, for sources that name the metric."""
