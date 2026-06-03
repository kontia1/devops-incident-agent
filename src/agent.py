"""Main agent loop: monitor -> detect -> diagnose -> heal -> report.

The agent runs autonomously with a configurable polling interval.
"""

import asyncio
import logging
import signal
import time
from typing import Any

from .alerter import Alert, Alerter
from .collector import Collector
from .database import Database
from .detector import Detector
from .diagnoser import Diagnoser
from .healer import Healer
from .incident_manager import IncidentManager
from .monitor import Monitor

logger = logging.getLogger(__name__)


class IncidentAgent:
    """Autonomous DevOps incident agent.

    Continuously monitors infrastructure, detects anomalies,
    diagnoses root causes, executes healing actions, and sends alerts.

    Pipeline per cycle:
    1. Monitor - Run health checks
    2. Detect - Identify anomalies
    3. Diagnose - LLM-powered root cause analysis
    4. Heal - Execute pre-approved healing actions
    5. Report - Send alerts and update incident records
    """

    def __init__(self, config: dict[str, Any]):
        self._config = config
        self._running = False
        self._cycle_count = 0

        # Initialize components
        self._db = Database(config.get("database", {}).get("path", "data/incidents.db"))
        self._monitor = Monitor(config)
        self._detector = Detector(config, db=self._db)
        self._collector = Collector(config)
        self._diagnoser = Diagnoser(config, db=self._db, collector=self._collector)
        self._healer = Healer(config, db=self._db)
        self._incident_mgr = IncidentManager(self._db, config)
        self._alerter = Alerter(config)

        # Agent settings
        self._interval = config.get("agent", {}).get("interval", 30)
        self._dry_run = config.get("agent", {}).get("dry_run", False)

    async def start(self):
        """Start the agent loop."""
        self._running = True
        logger.info(
            "Incident agent starting (interval=%ds, dry_run=%s)",
            self._interval, self._dry_run,
        )

        # Register signal handlers
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop)

        try:
            while self._running:
                await self._run_cycle()
                self._cycle_count += 1
                if self._running:
                    await asyncio.sleep(self._interval)
        except asyncio.CancelledError:
            logger.info("Agent loop cancelled")
        finally:
            logger.info("Agent stopped after %d cycles", self._cycle_count)

    def stop(self):
        """Stop the agent loop."""
        logger.info("Stopping agent...")
        self._running = False

    async def run_once(self) -> dict[str, Any]:
        """Run a single monitoring cycle and return results."""
        return await self._run_cycle()

    async def _run_cycle(self) -> dict[str, Any]:
        """Execute one monitoring cycle."""
        cycle_start = time.monotonic()
        self._cycle_count += 1
        logger.debug("Starting cycle %d", self._cycle_count)

        result = {
            "cycle": self._cycle_count,
            "checks": 0,
            "anomalies": 0,
            "incidents_created": 0,
            "diagnoses": 0,
            "healing_actions": 0,
            "alerts_sent": 0,
        }

        # Step 1: Monitor
        try:
            check_results = await self._monitor.check_all()
            result["checks"] = len(check_results)
            healthy_count = sum(1 for r in check_results if r.healthy)
            logger.info(
                "Cycle %d: %d/%d checks healthy",
                self._cycle_count, healthy_count, len(check_results),
            )
        except Exception as e:
            logger.error("Monitor failed: %s", e)
            return result

        # Step 2: Detect anomalies
        try:
            anomalies = self._detector.detect(check_results)
            result["anomalies"] = len(anomalies)
            if anomalies:
                logger.warning(
                    "Cycle %d: %d anomalies detected",
                    self._cycle_count, len(anomalies),
                )
        except Exception as e:
            logger.error("Detection failed: %s", e)
            return result

        # Step 3-5: Process each anomaly
        for anomaly in anomalies:
            try:
                # Create incident
                incident = self._incident_mgr.create_from_anomaly(anomaly)
                result["incidents_created"] += 1

                # Step 3: Diagnose
                diagnosis = None
                if self._config.get("llm", {}).get("enabled", True):
                    try:
                        diagnosis = await self._diagnoser.diagnose(anomaly)
                        if diagnosis:
                            result["diagnoses"] += 1
                            self._incident_mgr.add_diagnosis(
                                incident.id,
                                diagnosis.to_dict().get("explanation", ""),
                                diagnosis.root_cause,
                            )
                            logger.info(
                                "Diagnosis for %s: %s (confidence: %s)",
                                incident.id, diagnosis.root_cause, diagnosis.confidence,
                            )
                    except Exception as e:
                        logger.error("Diagnosis failed for %s: %s", incident.id, e)

                # Step 4: Heal
                healing_results = []
                try:
                    healing_results = await self._healer.heal(diagnosis, incident.id)
                    for hr in healing_results:
                        result["healing_actions"] += 1
                        self._incident_mgr.add_action_taken(
                            incident.id, hr.action,
                            hr.output or hr.error or "", hr.success,
                        )
                        logger.info(
                            "Healing %s/%s: %s",
                            incident.id, hr.action,
                            "success" if hr.success else f"failed: {hr.error}",
                        )
                except Exception as e:
                    logger.error("Healing failed for %s: %s", incident.id, e)

                # Step 5: Alert
                try:
                    alert = Alert(
                        title=f"[{anomaly.severity.upper()}] {anomaly.target_name}: {anomaly.anomaly_type}",
                        message=anomaly.description,
                        severity=anomaly.severity,
                        incident_id=incident.id,
                        target_name=anomaly.target_name,
                        metadata=anomaly.to_dict(),
                    )
                    alert_results = await self._alerter.send_alert(alert)
                    result["alerts_sent"] += sum(1 for v in alert_results.values() if v)
                except Exception as e:
                    logger.error("Alerting failed for %s: %s", incident.id, e)

                # Update incident status
                if any(hr.success for hr in healing_results):
                    self._incident_mgr.update_status(
                        incident.id, "mitigating",
                        "Auto-healing actions executed",
                    )
                else:
                    self._incident_mgr.update_status(
                        incident.id, "investigating",
                        "No successful healing actions",
                    )

            except Exception as e:
                logger.error("Error processing anomaly %s: %s", anomaly.name, e)

        # Check for resolved incidents (services recovered)
        await self._check_resolved(check_results)

        elapsed = time.monotonic() - cycle_start
        result["elapsed_seconds"] = round(elapsed, 2)
        logger.info(
            "Cycle %d complete in %.1fs: %d checks, %d anomalies, %d incidents",
            self._cycle_count, elapsed, result["checks"],
            result["anomalies"], result["incidents_created"],
        )
        return result

    async def _check_resolved(self, check_results: list):
        """Check if any active incidents are now resolved."""
        active = self._incident_mgr.get_active_incidents()
        healthy_targets = {r.name for r in check_results if r.healthy}

        for incident in active:
            target = incident.get("target_name", "")
            if target in healthy_targets:
                self._incident_mgr.update_status(
                    incident["id"], "resolved",
                    f"Target '{target}' is healthy again",
                )
                self._incident_mgr.add_resolution(
                    incident["id"],
                    f"Service '{target}' recovered automatically",
                )
                logger.info("Incident %s resolved: %s recovered", incident["id"], target)

    def get_status(self) -> dict[str, Any]:
        """Get agent status information."""
        active_incidents = self._incident_mgr.get_active_incidents()
        token_usage = self._db.get_token_usage()
        return {
            "running": self._running,
            "cycle_count": self._cycle_count,
            "interval": self._interval,
            "dry_run": self._dry_run,
            "active_incidents": len(active_incidents),
            "allowed_healing_actions": self._healer.get_allowed_actions(),
            "token_usage": token_usage,
        }
