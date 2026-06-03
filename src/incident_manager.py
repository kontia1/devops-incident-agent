"""Incident lifecycle management: open -> investigating -> mitigating -> resolved -> post-mortem."""

import logging
import time
import uuid
from datetime import datetime
from typing import Any

from .database import Database
from .detector import Anomaly

logger = logging.getLogger(__name__)

VALID_STATUSES = ("open", "investigating", "mitigating", "resolved", "post_mortem")
VALID_SEVERITIES = ("critical", "warning", "info")


class Incident:
    """Represents a tracked incident."""

    def __init__(
        self,
        incident_id: str,
        title: str,
        severity: str,
        status: str = "open",
        description: str = "",
        source: str = "agent",
        target_name: str = "",
        target_type: str = "",
        error_message: str = "",
        metrics: dict[str, Any] | None = None,
        diagnosis: str = "",
        resolution: str = "",
        opened_at: datetime | None = None,
        resolved_at: datetime | None = None,
    ):
        self.id = incident_id
        self.title = title
        self.severity = severity
        self.status = status
        self.description = description
        self.source = source
        self.target_name = target_name
        self.target_type = target_type
        self.error_message = error_message
        self.metrics = metrics or {}
        self.diagnosis = diagnosis
        self.resolution = resolution
        self.opened_at = opened_at or datetime.utcnow()
        self.resolved_at = resolved_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "severity": self.severity,
            "status": self.status,
            "description": self.description,
            "source": self.source,
            "target_name": self.target_name,
            "target_type": self.target_type,
            "error_message": self.error_message,
            "metrics": self.metrics,
            "diagnosis": self.diagnosis,
            "resolution": self.resolution,
            "opened_at": self.opened_at.isoformat() if self.opened_at else None,
            "resolved_at": self.resolved_at.isoformat() if self.resolved_at else None,
        }


class IncidentManager:
    """Manages the full incident lifecycle.

    Tracks incidents from detection through resolution and post-mortem,
    maintaining a timeline of all events and actions taken.
    """

    def __init__(self, db: Database, config: dict[str, Any] | None = None):
        self._db = db
        self._config = config or {}
        self._max_concurrent = self._config.get("agent", {}).get("max_concurrent_incidents", 50)

    def create_from_anomaly(self, anomaly: Anomaly) -> Incident:
        """Create a new incident from a detected anomaly."""
        incident_id = f"INC-{uuid.uuid4().hex[:8].upper()}"
        incident = Incident(
            incident_id=incident_id,
            title=f"{anomaly.anomaly_type}: {anomaly.target_name}",
            severity=anomaly.severity,
            description=anomaly.description,
            source="detector",
            target_name=anomaly.target_name,
            target_type=anomaly.target_type,
            error_message=anomaly.description,
            metrics=anomaly.metrics,
        )

        # Check for duplicate active incidents
        active = self._db.get_active_incidents()
        for existing in active:
            if (existing.get("target_name") == anomaly.target_name
                    and existing.get("severity") == anomaly.severity):
                logger.info(
                    "Duplicate incident for %s (existing: %s), skipping create",
                    anomaly.target_name, existing["id"],
                )
                return Incident(
                    incident_id=existing["id"],
                    title=existing.get("title", ""),
                    severity=existing.get("severity", "info"),
                    status=existing.get("status", "open"),
                    description=existing.get("description", ""),
                    target_name=existing.get("target_name", ""),
                    target_type=existing.get("target_type", ""),
                )

        # Check concurrent limit
        if len(active) >= self._max_concurrent:
            logger.warning(
                "Max concurrent incidents reached (%d), oldest will be auto-resolved",
                self._max_concurrent,
            )
            self._auto_resolve_oldest()

        # Persist incident
        self._db.create_incident(incident.to_dict())
        self._db.add_timeline_event(
            incident_id, "created",
            f"Incident created: {anomaly.anomaly_type} on {anomaly.target_name}",
            metadata=anomaly.to_dict(),
        )

        logger.info("Created incident %s: %s", incident_id, incident.title)
        return incident

    def update_status(
        self,
        incident_id: str,
        new_status: str,
        comment: str = "",
    ) -> bool:
        """Update incident status with timeline event."""
        if new_status not in VALID_STATUSES:
            logger.error("Invalid status: %s", new_status)
            return False

        incident = self._db.get_incident(incident_id)
        if not incident:
            logger.error("Incident not found: %s", incident_id)
            return False

        old_status = incident.get("status", "open")

        updates: dict[str, Any] = {"status": new_status}
        if new_status == "resolved":
            updates["resolved_at"] = datetime.utcnow().isoformat()

        self._db.update_incident(incident_id, updates)
        self._db.add_timeline_event(
            incident_id, "status_change",
            f"Status changed from '{old_status}' to '{new_status}'"
            + (f": {comment}" if comment else ""),
            metadata={"old_status": old_status, "new_status": new_status},
        )

        logger.info("Incident %s: %s -> %s", incident_id, old_status, new_status)
        return True

    def add_diagnosis(self, incident_id: str, diagnosis: str, root_cause: str = ""):
        """Record diagnosis findings on an incident."""
        self._db.update_incident(incident_id, {"diagnosis": diagnosis})
        self._db.add_timeline_event(
            incident_id, "diagnosis",
            f"Diagnosis: {root_cause or diagnosis[:100]}",
            metadata={"diagnosis": diagnosis, "root_cause": root_cause},
        )

    def add_resolution(self, incident_id: str, resolution: str):
        """Record resolution details."""
        self._db.update_incident(incident_id, {"resolution": resolution})
        self._db.add_timeline_event(
            incident_id, "resolution",
            f"Resolution: {resolution[:200]}",
        )

    def add_action_taken(
        self, incident_id: str, action: str, result: str, success: bool,
    ):
        """Record an action taken during incident response."""
        self._db.add_timeline_event(
            incident_id, "action",
            f"Action: {action} - {'Success' if success else 'Failed'}: {result[:200]}",
            metadata={"action": action, "success": success, "result": result},
        )

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        """Get incident details with timeline."""
        incident = self._db.get_incident(incident_id)
        if incident:
            incident["timeline"] = self._db.get_timeline(incident_id)
            incident["actions"] = self._db.get_actions(incident_id)
        return incident

    def list_incidents(
        self,
        status: str | None = None,
        severity: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List incidents with optional filters."""
        return self._db.list_incidents(status=status, severity=severity, limit=limit)

    def get_active_incidents(self) -> list[dict[str, Any]]:
        """Get all non-resolved incidents."""
        return self._db.get_active_incidents()

    def generate_post_mortem(self, incident_id: str) -> dict[str, Any] | None:
        """Generate a post-mortem report for a resolved incident."""
        incident = self._db.get_incident(incident_id)
        if not incident:
            return None

        timeline = self._db.get_timeline(incident_id)
        actions = self._db.get_actions(incident_id)

        post_mortem = {
            "incident_id": incident_id,
            "title": incident.get("title", ""),
            "severity": incident.get("severity", ""),
            "status": "post_mortem",
            "opened_at": incident.get("opened_at"),
            "resolved_at": incident.get("resolved_at"),
            "duration_minutes": self._calculate_duration(
                incident.get("opened_at"), incident.get("resolved_at")
            ),
            "summary": incident.get("description", ""),
            "root_cause": incident.get("diagnosis", "Not determined"),
            "resolution": incident.get("resolution", "Not documented"),
            "timeline": [
                {
                    "time": t.get("created_at"),
                    "event": t.get("event_type"),
                    "description": t.get("description"),
                }
                for t in timeline
            ],
            "actions_taken": [
                {
                    "action": a.get("action_type"),
                    "target": a.get("target"),
                    "success": bool(a.get("success")),
                    "result": a.get("result"),
                }
                for a in actions
            ],
            "lessons_learned": [],
            "prevention_measures": [],
        }

        # Update incident status to post_mortem
        self._db.update_incident(incident_id, {"status": "post_mortem"})
        self._db.add_timeline_event(
            incident_id, "post_mortem",
            "Post-mortem report generated",
        )

        return post_mortem

    @staticmethod
    def _calculate_duration(opened: str | None, resolved: str | None) -> float | None:
        """Calculate incident duration in minutes."""
        if not opened or not resolved:
            return None
        try:
            if isinstance(opened, str):
                opened_dt = datetime.fromisoformat(opened)
            else:
                opened_dt = opened
            if isinstance(resolved, str):
                resolved_dt = datetime.fromisoformat(resolved)
            else:
                resolved_dt = resolved
            delta = resolved_dt - opened_dt
            return round(delta.total_seconds() / 60, 1)
        except Exception:
            return None

    def _auto_resolve_oldest(self):
        """Auto-resolve the oldest active incident."""
        active = self._db.get_active_incidents()
        if active:
            oldest = active[-1]
            self.update_status(
                oldest["id"], "resolved",
                "Auto-resolved: max concurrent incidents limit reached",
            )
