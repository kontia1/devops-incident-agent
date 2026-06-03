"""Auto-healing actions: restart service, clear cache, scale up, rollback, rotate logs."""

import asyncio
import logging
import subprocess
import time
from typing import Any

from .database import Database
from .diagnoser import Diagnosis

logger = logging.getLogger(__name__)


class HealingResult:
    """Result of a healing action."""

    def __init__(
        self,
        action: str,
        target: str,
        success: bool,
        output: str = "",
        error: str | None = None,
    ):
        self.action = action
        self.target = target
        self.success = success
        self.output = output
        self.error = error
        self.timestamp = time.time()

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "target": self.target,
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "timestamp": self.timestamp,
        }


class Healer:
    """Auto-healing engine.

    Executes pre-approved healing actions with rate limiting and cooldowns.
    Supports dry-run mode for safe testing.
    """

    def __init__(self, config: dict[str, Any], db: Database | None = None):
        self._config = config
        self._db = db
        self._healing_config = config.get("healing", {})
        self._allowed_actions = set(self._healing_config.get("allowed_actions", []))
        self._dry_run = config.get("agent", {}).get("dry_run", False)
        # Track action execution times for rate limiting
        self._action_history: dict[str, list[float]] = {}

    @property
    def is_dry_run(self) -> bool:
        return self._dry_run

    async def heal(
        self,
        diagnosis: Diagnosis | None,
        incident_id: str | None = None,
    ) -> list[HealingResult]:
        """Execute healing actions based on diagnosis.

        Only executes actions that are:
        1. In the allowed actions whitelist
        2. Within rate limits
        3. Not in cooldown
        """
        if not diagnosis:
            logger.info("No diagnosis available, skipping healing")
            return []

        results = []
        for action_spec in diagnosis.recommended_actions:
            action_type = action_spec.get("action", "")
            target = action_spec.get("target", "")

            # Check if action is allowed
            if action_type not in self._allowed_actions:
                logger.warning(
                    "Action '%s' not in whitelist, skipping. Allowed: %s",
                    action_type, self._allowed_actions,
                )
                continue

            # Check rate limits
            if not self._check_rate_limit(action_type):
                logger.warning("Action '%s' rate limited, skipping", action_type)
                continue

            # Execute action
            result = await self._execute_action(action_type, target, action_spec)

            # Log result
            if self._db:
                self._db.log_action({
                    "incident_id": incident_id,
                    "action_type": action_type,
                    "target": target,
                    "parameters": action_spec,
                    "result": result.output or result.error,
                    "success": result.success,
                    "dry_run": self._dry_run,
                })
                self._db.log_healing({
                    "incident_id": incident_id,
                    "action_type": action_type,
                    "target": target,
                    "parameters": action_spec,
                    "output": result.output,
                    "success": result.success,
                })

            results.append(result)

        return results

    async def execute_action(
        self,
        action_type: str,
        target: str,
        parameters: dict[str, Any] | None = None,
        incident_id: str | None = None,
    ) -> HealingResult:
        """Execute a single healing action (public interface)."""
        if action_type not in self._allowed_actions:
            return HealingResult(
                action=action_type, target=target,
                success=False, error=f"Action '{action_type}' not in whitelist",
            )

        if not self._check_rate_limit(action_type):
            return HealingResult(
                action=action_type, target=target,
                success=False, error="Rate limited",
            )

        spec = (parameters or {}).copy()
        spec["action"] = action_type
        spec["target"] = target
        return await self._execute_action(action_type, target, spec)

    async def _execute_action(
        self, action_type: str, target: str, spec: dict[str, Any],
    ) -> HealingResult:
        """Execute a healing action."""
        if self._dry_run:
            logger.info("[DRY RUN] Would execute: %s on %s", action_type, target)
            return HealingResult(
                action=action_type, target=target,
                success=True, output=f"[DRY RUN] Would execute {action_type} on {target}",
            )

        logger.info("Executing healing action: %s on %s", action_type, target)

        action_map = {
            "restart_service": self._restart_service,
            "clear_cache": self._clear_cache,
            "scale_up": self._scale_up,
            "rollback_deployment": self._rollback_deployment,
            "rotate_logs": self._rotate_logs,
            "restart_container": self._restart_container,
            "restart_pod": self._restart_pod,
            "flush_dns": self._flush_dns,
            "kill_process": self._kill_process,
        }

        handler = action_map.get(action_type)
        if not handler:
            return HealingResult(
                action=action_type, target=target,
                success=False, error=f"Unknown action: {action_type}",
            )

        try:
            result = await handler(target, spec)
            self._record_action(action_type)
            return result
        except Exception as e:
            logger.error("Healing action failed: %s", e)
            return HealingResult(
                action=action_type, target=target,
                success=False, error=str(e),
            )

    async def _restart_service(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Restart a systemd service."""
        cmd = ["systemctl", "restart", target]
        return await self._run_command(cmd, "restart_service", target)

    async def _clear_cache(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Clear system or application cache."""
        cache_type = spec.get("cache_type", "system")
        if cache_type == "system":
            cmd = ["sync", "&&", "echo", "3", ">", "/proc/sys/vm/drop_caches"]
            return await self._run_command(
                ["sh", "-c", "sync && echo 3 > /proc/sys/vm/drop_caches"],
                "clear_cache", target,
            )
        elif cache_type == "redis":
            cmd = ["redis-cli", "FLUSHALL"]
            return await self._run_command(cmd, "clear_cache", target)
        return HealingResult(
            action="clear_cache", target=target,
            success=False, error=f"Unknown cache type: {cache_type}",
        )

    async def _scale_up(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Scale up a deployment or service."""
        replicas = spec.get("replicas", 1)
        # Try Kubernetes first
        cmd = ["kubectl", "scale", "deployment", target, f"--replicas={replicas}"]
        result = await self._run_command(cmd, "scale_up", target)
        if result.success:
            return result
        # Fall back to Docker Compose
        cmd = ["docker", "compose", "up", "-d", "--scale", f"{target}={replicas}"]
        return await self._run_command(cmd, "scale_up", target)

    async def _rollback_deployment(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Rollback a Kubernetes deployment."""
        cmd = ["kubectl", "rollout", "undo", f"deployment/{target}"]
        return await self._run_command(cmd, "rollback_deployment", target)

    async def _rotate_logs(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Rotate logs for a service."""
        cmd = ["logrotate", "-f", f"/etc/logrotate.d/{target}"]
        result = await self._run_command(cmd, "rotate_logs", target)
        if not result.success:
            # Fallback: truncate log file
            cmd = ["sh", "-c", f"truncate -s 0 {target}"]
            return await self._run_command(cmd, "rotate_logs", target)
        return result

    async def _restart_container(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Restart a Docker container."""
        cmd = ["docker", "restart", target]
        return await self._run_command(cmd, "restart_container", target)

    async def _restart_pod(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Restart a Kubernetes pod by deleting it (deployment will recreate)."""
        namespace = spec.get("namespace", "default")
        cmd = ["kubectl", "delete", "pod", target, "-n", namespace]
        return await self._run_command(cmd, "restart_pod", target)

    async def _flush_dns(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Flush DNS cache."""
        cmd = ["systemctl", "restart", "systemd-resolved"]
        return await self._run_command(cmd, "flush_dns", target)

    async def _kill_process(self, target: str, spec: dict[str, Any]) -> HealingResult:
        """Kill a process by name or PID."""
        signal = spec.get("signal", "TERM")
        if target.isdigit():
            cmd = ["kill", f"-{signal}", target]
        else:
            cmd = ["pkill", f"-{signal}", target]
        return await self._run_command(cmd, "kill_process", target)

    async def _run_command(
        self, cmd: list[str], action: str, target: str,
    ) -> HealingResult:
        """Run a shell command and capture output."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            output = stdout.decode().strip()
            error = stderr.decode().strip()

            if proc.returncode == 0:
                return HealingResult(
                    action=action, target=target,
                    success=True, output=output,
                )
            else:
                return HealingResult(
                    action=action, target=target,
                    success=False, output=output, error=error,
                )
        except FileNotFoundError:
            return HealingResult(
                action=action, target=target,
                success=False, error=f"Command not found: {cmd[0]}",
            )
        except Exception as e:
            return HealingResult(
                action=action, target=target,
                success=False, error=str(e),
            )

    def _check_rate_limit(self, action_type: str) -> bool:
        """Check if an action is within rate limits."""
        action_config = self._healing_config.get(action_type, {})
        cooldown = action_config.get("cooldown_seconds", 60)
        max_per_hour = action_config.get("max_per_hour", 10)

        now = time.time()
        history = self._action_history.get(action_type, [])

        # Clean old entries (older than 1 hour)
        history = [t for t in history if now - t < 3600]
        self._action_history[action_type] = history

        # Check rate limit
        if len(history) >= max_per_hour:
            return False

        # Check cooldown
        if history and (now - history[-1]) < cooldown:
            return False

        return True

    def _record_action(self, action_type: str):
        """Record an action execution for rate limiting."""
        self._action_history.setdefault(action_type, []).append(time.time())

    def get_allowed_actions(self) -> list[str]:
        """Return list of allowed healing actions."""
        return sorted(self._allowed_actions)
