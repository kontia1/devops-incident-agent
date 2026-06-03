"""SQLite database layer for incidents, actions, metrics, and healing logs."""

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class Database:
    """Thread-safe SQLite database for incident and metrics storage."""

    def __init__(self, db_path: str = "data/incidents.db"):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        """Get a thread-local database connection."""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            self._local.conn = sqlite3.connect(
                str(self._db_path),
                detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES,
            )
            self._local.conn.row_factory = sqlite3.Row
            self._local.conn.execute("PRAGMA journal_mode=WAL")
            self._local.conn.execute("PRAGMA foreign_keys=ON")
        return self._local.conn

    @contextmanager
    def transaction(self):
        """Context manager for database transactions."""
        conn = self._get_conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def _init_schema(self):
        """Initialize database schema."""
        with self.transaction() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT,
                    severity TEXT NOT NULL CHECK(severity IN ('critical', 'warning', 'info')),
                    status TEXT NOT NULL DEFAULT 'open'
                        CHECK(status IN ('open', 'investigating', 'mitigating', 'resolved', 'post_mortem')),
                    source TEXT,
                    target_name TEXT,
                    target_type TEXT,
                    error_message TEXT,
                    metrics_json TEXT,
                    diagnosis TEXT,
                    resolution TEXT,
                    opened_at TIMESTAMP NOT NULL,
                    resolved_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS incident_timeline (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    description TEXT,
                    actor TEXT DEFAULT 'agent',
                    metadata_json TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (incident_id) REFERENCES incidents(id)
                );

                CREATE TABLE IF NOT EXISTS actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id TEXT,
                    action_type TEXT NOT NULL,
                    target TEXT,
                    parameters_json TEXT,
                    result TEXT,
                    success INTEGER DEFAULT 0,
                    dry_run INTEGER DEFAULT 0,
                    token_usage_json TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (incident_id) REFERENCES incidents(id)
                );

                CREATE TABLE IF NOT EXISTS metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_name TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    metric_name TEXT NOT NULL,
                    metric_value REAL NOT NULL,
                    metadata_json TEXT,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS healing_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id TEXT,
                    action_type TEXT NOT NULL,
                    target TEXT,
                    parameters_json TEXT,
                    output TEXT,
                    exit_code INTEGER,
                    success INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (incident_id) REFERENCES incidents(id)
                );

                CREATE TABLE IF NOT EXISTS token_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    operation TEXT NOT NULL,
                    model TEXT,
                    prompt_tokens INTEGER DEFAULT 0,
                    completion_tokens INTEGER DEFAULT 0,
                    total_tokens INTEGER DEFAULT 0,
                    cost_usd REAL DEFAULT 0.0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status);
                CREATE INDEX IF NOT EXISTS idx_incidents_severity ON incidents(severity);
                CREATE INDEX IF NOT EXISTS idx_incidents_opened_at ON incidents(opened_at);
                CREATE INDEX IF NOT EXISTS idx_timeline_incident ON incident_timeline(incident_id);
                CREATE INDEX IF NOT EXISTS idx_actions_incident ON actions(incident_id);
                CREATE INDEX IF NOT EXISTS idx_metrics_target ON metrics(target_name, recorded_at);
                CREATE INDEX IF NOT EXISTS idx_healing_incident ON healing_logs(incident_id);
            """)
        logger.info("Database schema initialized at %s", self._db_path)

    # --- Incident CRUD ---

    def create_incident(self, incident: dict[str, Any]) -> str:
        """Create a new incident record."""
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO incidents (id, title, description, severity, status, source,
                    target_name, target_type, error_message, metrics_json, opened_at)
                VALUES (:id, :title, :description, :severity, :status, :source,
                    :target_name, :target_type, :error_message, :metrics_json, :opened_at)
            """, {
                "id": incident["id"],
                "title": incident.get("title", ""),
                "description": incident.get("description", ""),
                "severity": incident.get("severity", "info"),
                "status": incident.get("status", "open"),
                "source": incident.get("source", "agent"),
                "target_name": incident.get("target_name", ""),
                "target_type": incident.get("target_type", ""),
                "error_message": incident.get("error_message", ""),
                "metrics_json": json.dumps(incident.get("metrics", {})),
                "opened_at": incident.get("opened_at", datetime.utcnow()),
            })
        logger.info("Created incident %s: %s", incident["id"], incident["title"])
        return incident["id"]

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        """Retrieve an incident by ID."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM incidents WHERE id = ?", (incident_id,)
        ).fetchone()
        if row:
            return self._row_to_dict(row)
        return None

    def update_incident(self, incident_id: str, updates: dict[str, Any]):
        """Update incident fields."""
        if "metrics" in updates:
            updates["metrics_json"] = json.dumps(updates.pop("metrics"))
        if "resolved_at" in updates and isinstance(updates["resolved_at"], str):
            updates["resolved_at"] = datetime.fromisoformat(updates["resolved_at"])
        set_clause = ", ".join(f"{k} = :{k}" for k in updates)
        updates["id"] = incident_id
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE incidents SET {set_clause} WHERE id = :id", updates
            )

    def list_incidents(
        self,
        status: str | None = None,
        severity: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List incidents with optional filters."""
        conn = self._get_conn()
        query = "SELECT * FROM incidents WHERE 1=1"
        params: list[Any] = []
        if status:
            query += " AND status = ?"
            params.append(status)
        if severity:
            query += " AND severity = ?"
            params.append(severity)
        query += " ORDER BY opened_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_active_incidents(self) -> list[dict[str, Any]]:
        """Get all non-resolved incidents."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM incidents WHERE status NOT IN ('resolved', 'post_mortem') "
            "ORDER BY opened_at DESC"
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    # --- Timeline ---

    def add_timeline_event(
        self,
        incident_id: str,
        event_type: str,
        description: str,
        actor: str = "agent",
        metadata: dict | None = None,
    ):
        """Add a timeline event to an incident."""
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO incident_timeline
                    (incident_id, event_type, description, actor, metadata_json)
                VALUES (?, ?, ?, ?, ?)
            """, (
                incident_id, event_type, description, actor,
                json.dumps(metadata) if metadata else None,
            ))

    def get_timeline(self, incident_id: str) -> list[dict[str, Any]]:
        """Get timeline events for an incident."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM incident_timeline WHERE incident_id = ? ORDER BY created_at",
            (incident_id,),
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    # --- Actions ---

    def log_action(self, action: dict[str, Any]):
        """Log an action taken by the agent."""
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO actions (incident_id, action_type, target,
                    parameters_json, result, success, dry_run, token_usage_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                action.get("incident_id"),
                action["action_type"],
                action.get("target"),
                json.dumps(action.get("parameters", {})),
                action.get("result"),
                1 if action.get("success") else 0,
                1 if action.get("dry_run") else 0,
                json.dumps(action.get("token_usage")) if action.get("token_usage") else None,
            ))

    def get_actions(self, incident_id: str | None = None, limit: int = 100) -> list[dict]:
        """Get actions, optionally filtered by incident."""
        conn = self._get_conn()
        if incident_id:
            rows = conn.execute(
                "SELECT * FROM actions WHERE incident_id = ? ORDER BY created_at DESC LIMIT ?",
                (incident_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM actions ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    # --- Metrics ---

    def record_metric(
        self, target_name: str, target_type: str,
        metric_name: str, metric_value: float,
        metadata: dict | None = None,
    ):
        """Record a metric data point."""
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO metrics (target_name, target_type, metric_name, metric_value, metadata_json)
                VALUES (?, ?, ?, ?, ?)
            """, (
                target_name, target_type, metric_name, metric_value,
                json.dumps(metadata) if metadata else None,
            ))

    def get_metrics(
        self, target_name: str, metric_name: str | None = None,
        since: datetime | None = None, limit: int = 1000,
    ) -> list[dict]:
        """Retrieve metric data points."""
        conn = self._get_conn()
        query = "SELECT * FROM metrics WHERE target_name = ?"
        params: list[Any] = [target_name]
        if metric_name:
            query += " AND metric_name = ?"
            params.append(metric_name)
        if since:
            query += " AND recorded_at >= ?"
            params.append(since)
        query += " ORDER BY recorded_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    # --- Healing logs ---

    def log_healing(self, log: dict[str, Any]):
        """Log a healing action execution."""
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO healing_logs (incident_id, action_type, target,
                    parameters_json, output, exit_code, success)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                log.get("incident_id"),
                log["action_type"],
                log.get("target"),
                json.dumps(log.get("parameters", {})),
                log.get("output"),
                log.get("exit_code"),
                1 if log.get("success") else 0,
            ))

    # --- Token usage ---

    def record_token_usage(self, usage: dict[str, Any]):
        """Record LLM token usage."""
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO token_usage (operation, model, prompt_tokens,
                    completion_tokens, total_tokens, cost_usd)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                usage["operation"],
                usage.get("model", "unknown"),
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
                usage.get("total_tokens", 0),
                usage.get("cost_usd", 0.0),
            ))

    def get_token_usage(self, since: datetime | None = None) -> dict[str, Any]:
        """Get aggregated token usage statistics."""
        conn = self._get_conn()
        query = "SELECT SUM(prompt_tokens) as prompt, SUM(completion_tokens) as completion, SUM(total_tokens) as total, SUM(cost_usd) as cost FROM token_usage"
        params = []
        if since:
            query += " WHERE created_at >= ?"
            params.append(since)
        row = conn.execute(query, params).fetchone()
        return {
            "prompt_tokens": row["prompt"] or 0,
            "completion_tokens": row["completion"] or 0,
            "total_tokens": row["total"] or 0,
            "cost_usd": row["cost"] or 0.0,
        }

    # --- Cleanup ---

    def cleanup(self, retention_days: int = 90):
        """Remove data older than retention period."""
        cutoff = datetime.utcnow() - timedelta(days=retention_days)
        with self.transaction() as conn:
            for table in ["incidents", "actions", "metrics", "healing_logs", "token_usage"]:
                conn.execute(
                    f"DELETE FROM {table} WHERE created_at < ?", (cutoff,)
                )
            conn.execute(
                "DELETE FROM incident_timeline WHERE created_at < ?", (cutoff,)
            )
        logger.info("Cleaned up data older than %d days", retention_days)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        """Convert a sqlite3 Row to a dictionary."""
        d = dict(row)
        updates = {}
        for key, val in d.items():
            if key.endswith("_json") and val and isinstance(val, str):
                try:
                    updates[key.replace("_json", "")] = json.loads(val)
                except json.JSONDecodeError:
                    pass
        d.update(updates)
        return d
