"""Infrastructure monitoring: health checks for endpoints, ports, processes, containers, pods."""

import asyncio
import logging
import socket
import time
from typing import Any

import aiohttp
import docker
import psutil

logger = logging.getLogger(__name__)


class HealthCheckResult:
    """Result of a single health check."""

    def __init__(
        self,
        name: str,
        target_type: str,
        healthy: bool,
        response_time_ms: float = 0.0,
        status_code: int | None = None,
        error: str | None = None,
        metrics: dict[str, Any] | None = None,
    ):
        self.name = name
        self.target_type = target_type
        self.healthy = healthy
        self.response_time_ms = response_time_ms
        self.status_code = status_code
        self.error = error
        self.metrics = metrics or {}
        self.timestamp = time.time()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "target_type": self.target_type,
            "healthy": self.healthy,
            "response_time_ms": self.response_time_ms,
            "status_code": self.status_code,
            "error": self.error,
            "metrics": self.metrics,
            "timestamp": self.timestamp,
        }


class Monitor:
    """Infrastructure health monitor.

    Performs HTTP, TCP, process, resource, Docker, and Kubernetes health checks.
    """

    def __init__(self, config: dict[str, Any]):
        self._targets = config.get("targets", {})
        self._thresholds = config.get("thresholds", {})
        self._docker_client: docker.DockerClient | None = None

    def _get_docker_client(self) -> docker.DockerClient | None:
        """Lazy-initialize Docker client."""
        if self._docker_client is None:
            try:
                self._docker_client = docker.from_env()
                self._docker_client.ping()
            except Exception as e:
                logger.warning("Docker not available: %s", e)
                self._docker_client = None
        return self._docker_client

    async def check_all(self) -> list[HealthCheckResult]:
        """Run all configured health checks concurrently."""
        tasks = []
        targets = self._targets

        # HTTP endpoint checks
        for ep in targets.get("http_endpoints", []):
            tasks.append(self.check_http_endpoint(ep))

        # TCP port checks
        for port_check in targets.get("tcp_ports", []):
            tasks.append(self.check_tcp_port(port_check))

        # Process checks
        for proc in targets.get("processes", []):
            tasks.append(self.check_process(proc))

        # Docker container checks
        for container in targets.get("docker_containers", []):
            tasks.append(self.check_docker_container(container))

        # System resource checks
        tasks.append(self.check_system_resources())

        results = await asyncio.gather(*tasks, return_exceptions=True)
        # Filter out exceptions and log them
        valid_results = []
        for r in results:
            if isinstance(r, Exception):
                logger.error("Health check exception: %s", r)
            else:
                valid_results.append(r)
        return valid_results

    async def check_http_endpoint(self, endpoint: dict[str, Any]) -> HealthCheckResult:
        """Check HTTP endpoint health."""
        name = endpoint.get("name", endpoint.get("url", "unknown"))
        url = endpoint["url"]
        method = endpoint.get("method", "GET")
        timeout = endpoint.get("timeout", 10)
        expected_status = endpoint.get("expected_status", 200)

        try:
            start = time.monotonic()
            async with aiohttp.ClientSession() as session:
                async with session.request(
                    method, url,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                    ssl=False,
                ) as resp:
                    elapsed = (time.monotonic() - start) * 1000
                    healthy = resp.status == expected_status
                    return HealthCheckResult(
                        name=name,
                        target_type="http_endpoint",
                        healthy=healthy,
                        response_time_ms=round(elapsed, 2),
                        status_code=resp.status,
                        error=None if healthy else f"Expected {expected_status}, got {resp.status}",
                        metrics={"response_time_ms": round(elapsed, 2), "status_code": resp.status},
                    )
        except asyncio.TimeoutError:
            return HealthCheckResult(
                name=name, target_type="http_endpoint",
                healthy=False, error=f"Timeout after {timeout}s",
            )
        except Exception as e:
            return HealthCheckResult(
                name=name, target_type="http_endpoint",
                healthy=False, error=str(e),
            )

    async def check_tcp_port(self, check: dict[str, Any]) -> HealthCheckResult:
        """Check TCP port connectivity."""
        name = check.get("name", f"{check['host']}:{check['port']}")
        host = check["host"]
        port = check["port"]
        timeout = check.get("timeout", 5)

        try:
            start = time.monotonic()
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=timeout
            )
            elapsed = (time.monotonic() - start) * 1000
            writer.close()
            await writer.wait_closed()
            return HealthCheckResult(
                name=name, target_type="tcp_port",
                healthy=True, response_time_ms=round(elapsed, 2),
                metrics={"response_time_ms": round(elapsed, 2)},
            )
        except Exception as e:
            return HealthCheckResult(
                name=name, target_type="tcp_port",
                healthy=False, error=str(e),
            )

    async def check_process(self, check: dict[str, Any]) -> HealthCheckResult:
        """Check if a process is running."""
        name = check.get("name", check.get("pattern", "unknown"))
        pattern = check["pattern"]

        try:
            found = False
            proc_metrics = {}
            for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
                if pattern.lower() in proc.info["name"].lower():
                    found = True
                    proc_metrics = {
                        "pid": proc.info["pid"],
                        "cpu_percent": proc.info.get("cpu_percent", 0),
                        "memory_percent": proc.info.get("memory_percent", 0),
                    }
                    break

            return HealthCheckResult(
                name=name, target_type="process",
                healthy=found,
                error=None if found else f"Process matching '{pattern}' not found",
                metrics=proc_metrics,
            )
        except Exception as e:
            return HealthCheckResult(
                name=name, target_type="process",
                healthy=False, error=str(e),
            )

    async def check_docker_container(self, check: dict[str, Any]) -> HealthCheckResult:
        """Check Docker container status."""
        name = check.get("name", check.get("container", "unknown"))
        container_name = check["container"]
        restart_threshold = check.get("restart_threshold", 5)

        def _sync_check():
            client = self._get_docker_client()
            if not client:
                return HealthCheckResult(
                    name=name, target_type="docker_container",
                    healthy=False, error="Docker not available",
                )
            try:
                container = client.containers.get(container_name)
                status = container.status
                restart_count = container.attrs.get("RestartCount", 0)
                healthy = status == "running" and restart_count < restart_threshold
                return HealthCheckResult(
                    name=name, target_type="docker_container",
                    healthy=healthy,
                    error=None if healthy else f"Status={status}, restarts={restart_count}",
                    metrics={
                        "status": status,
                        "restart_count": restart_count,
                        "image": container.image.tags[0] if container.image.tags else "unknown",
                    },
                )
            except docker.errors.NotFound:
                return HealthCheckResult(
                    name=name, target_type="docker_container",
                    healthy=False, error=f"Container '{container_name}' not found",
                )
            except Exception as e:
                return HealthCheckResult(
                    name=name, target_type="docker_container",
                    healthy=False, error=str(e),
                )

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _sync_check)

    async def check_system_resources(self) -> HealthCheckResult:
        """Check system CPU, memory, and disk usage."""
        try:
            cpu = psutil.cpu_percent(interval=0.1)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage("/")

            cpu_thresh = self._thresholds.get("cpu_percent", 85.0)
            mem_thresh = self._thresholds.get("memory_percent", 90.0)
            disk_thresh = self._thresholds.get("disk_percent", 85.0)

            issues = []
            if cpu > cpu_thresh:
                issues.append(f"CPU {cpu:.1f}% > {cpu_thresh}%")
            if mem.percent > mem_thresh:
                issues.append(f"Memory {mem.percent:.1f}% > {mem_thresh}%")
            if disk.percent > disk_thresh:
                issues.append(f"Disk {disk.percent:.1f}% > {disk_thresh}%")

            metrics = {
                "cpu_percent": cpu,
                "memory_percent": mem.percent,
                "memory_used_gb": round(mem.used / (1030**3), 2),
                "memory_total_gb": round(mem.total / (1030**3), 2),
                "disk_percent": disk.percent,
                "disk_used_gb": round(disk.used / (1030**3), 2),
                "disk_total_gb": round(disk.total / (1030**3), 2),
            }

            return HealthCheckResult(
                name="system_resources",
                target_type="system",
                healthy=len(issues) == 0,
                error="; ".join(issues) if issues else None,
                metrics=metrics,
            )
        except Exception as e:
            return HealthCheckResult(
                name="system_resources", target_type="system",
                healthy=False, error=str(e),
            )
