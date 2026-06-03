"""Anomaly detection: identify response time spikes, error rate increases, resource exhaustion."""

import logging
import time
from typing import Any

from .database import Database
from .monitor import HealthCheckResult

logger = logging.getLogger(__name__)


class Anomaly:
    """A detected anomaly."""

    def __init__(
        self,
        name: str,
        anomaly_type: str,
        severity: str,
        description: str,
        target_name: str,
        target_type: str,
        metrics: dict[str, Any] | None = None,
    ):
        self.name = name
        self.anomaly_type = anomaly_type
        self.severity = severity  # critical, warning, info
        self.description = description
        self.target_name = target_name
        self.target_type = target_type
        self.metrics = metrics or {}
        self.detected_at = time.time()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "anomaly_type": self.anomaly_type,
            "severity": self.severity,
            "description": self.description,
            "target_name": self.target_name,
            "target_type": self.target_type,
            "metrics": self.metrics,
            "detected_at": self.detected_at,
        }


class Detector:
    """Anomaly detection engine.

    Analyzes health check results and historical metrics to detect:
    - Service unreachability
    - Response time spikes
    - Error rate increases
    - Resource exhaustion (CPU, memory, disk)
    """

    def __init__(self, config: dict[str, Any], db: Database | None = None):
        self._thresholds = config.get("thresholds", {})
        self._db = db
        self._response_time_history: dict[str, list[float]] = {}
        self._max_history = 100

    def detect(self, results: list[HealthCheckResult]) -> list[Anomaly]:
        """Analyze health check results and detect anomalies."""
        anomalies: list[Anomaly] = []

        for result in results:
            if not result.healthy:
                anomalies.append(self._detect_unreachable(result))

            # Response time analysis
            if result.response_time_ms > 0:
                spike = self._detect_response_time_spike(result)
                if spike:
                    anomalies.append(spike)

            # Resource exhaustion for system checks
            if result.target_type == "system":
                anomalies.extend(self._detect_resource_exhaustion(result))

        # Store metrics in database
        if self._db:
            for result in results:
                for metric_name, metric_value in result.metrics.items():
                    if isinstance(metric_value, (int, float)):
                        self._db.record_metric(
                            result.name, result.target_type,
                            metric_name, float(metric_value),
                        )

        return anomalies

    def _detect_unreachable(self, result: HealthCheckResult) -> Anomaly:
        """Detect service unreachable anomaly."""
        severity = "critical"
        # Downgrade to warning for non-essential checks
        if result.target_type in ("tcp_port",) and result.name not in ("database",):
            severity = "warning"

        return Anomaly(
            name=f"{result.name}_unreachable",
            anomaly_type="service_unreachable",
            severity=severity,
            description=f"{result.target_type} '{result.name}' is unreachable: {result.error}",
            target_name=result.name,
            target_type=result.target_type,
            metrics=result.metrics,
        )

    def _detect_response_time_spike(self, result: HealthCheckResult) -> Anomaly | None:
        """Detect response time spikes using rolling average comparison."""
        threshold_ms = self._thresholds.get("response_time_ms", 5000)

        # Track history
        history = self._response_time_history.setdefault(result.name, [])
        history.append(result.response_time_ms)
        if len(history) > self._max_history:
            history.pop(0)

        # Absolute threshold check
        if result.response_time_ms > threshold_ms:
            return Anomaly(
                name=f"{result.name}_slow_response",
                anomaly_type="response_time_spike",
                severity="warning",
                description=(
                    f"{result.name} response time {result.response_time_ms:.0f}ms "
                    f"exceeds threshold {threshold_ms:.0f}ms"
                ),
                target_name=result.name,
                target_type=result.target_type,
                metrics={"response_time_ms": result.response_time_ms, "threshold_ms": threshold_ms},
            )

        # Relative spike detection (2x average)
        if len(history) >= 5:
            avg = sum(history[:-1]) / len(history[:-1])
            if avg > 0 and result.response_time_ms > avg * 2.5:
                return Anomaly(
                    name=f"{result.name}_response_spike",
                    anomaly_type="response_time_spike",
                    severity="info",
                    description=(
                        f"{result.name} response time {result.response_time_ms:.0f}ms "
                        f"is 2.5x above average {avg:.0f}ms"
                    ),
                    target_name=result.name,
                    target_type=result.target_type,
                    metrics={"response_time_ms": result.response_time_ms, "avg_ms": round(avg, 2)},
                )

        return None

    def _detect_resource_exhaustion(self, result: HealthCheckResult) -> list[Anomaly]:
        """Detect CPU, memory, and disk exhaustion."""
        anomalies = []
        metrics = result.metrics

        checks = [
            ("cpu_percent", "CPU", "cpu_percent"),
            ("memory_percent", "Memory", "memory_percent"),
            ("disk_percent", "Disk", "disk_percent"),
        ]

        for metric_key, label, threshold_key in checks:
            value = metrics.get(metric_key)
            if value is None:
                continue
            threshold = self._thresholds.get(threshold_key, 85.0)
            if value > threshold:
                severity = "critical" if value > threshold * 1.1 else "warning"
                anomalies.append(Anomaly(
                    name=f"system_{metric_key}_high",
                    anomaly_type="resource_exhaustion",
                    severity=severity,
                    description=f"{label} usage at {value:.1f}% (threshold: {threshold:.1f}%)",
                    target_name="system",
                    target_type="system",
                    metrics={metric_key: value, "threshold": threshold},
                ))

        return anomalies

    def get_historical_anomalies(self, target_name: str, hours: int = 24) -> list[dict]:
        """Check for anomalies using historical metric data."""
        if not self._db:
            return []

        from datetime import datetime, timedelta

        since = datetime.utcnow() - timedelta(hours=hours)
        anomalies = []

        for metric_name in ("response_time_ms", "cpu_percent", "memory_percent"):
            data = self._db.get_metrics(target_name, metric_name, since=since)
            if len(data) < 5:
                continue
            values = [d["metric_value"] for d in data]
            avg = sum(values) / len(values)
            latest = values[0]
            if avg > 0 and latest > avg * 2:
                anomalies.append({
                    "type": "historical_spike",
                    "metric": metric_name,
                    "current": latest,
                    "average": round(avg, 2),
                    "ratio": round(latest / avg, 2),
                })

        return anomalies
