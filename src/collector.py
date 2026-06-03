"""Collect metrics and logs from Prometheus, Grafana, Docker, systemd journal, file logs."""

import logging
import subprocess
from datetime import datetime
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)


class Collector:
    """Metrics and log collector.

    Gathers data from multiple sources: Prometheus, Grafana API,
    Docker API, systemd journal, and file-based logs.
    """

    def __init__(self, config: dict[str, Any]):
        self._collectors_config = config.get("collectors", {})
        self._docker_client = None

    def _get_docker_client(self):
        """Lazy-initialize Docker client."""
        if self._docker_client is None:
            try:
                import docker
                self._docker_client = docker.from_env()
                self._docker_client.ping()
            except Exception as e:
                logger.warning("Docker not available: %s", e)
                self._docker_client = None
        return self._docker_client

    async def collect_all(self) -> dict[str, Any]:
        """Collect metrics from all configured sources."""
        results = {}

        prom_config = self._collectors_config.get("prometheus", {})
        if prom_config.get("enabled", False):
            results["prometheus"] = await self.collect_prometheus_metrics(prom_config)

        grafana_config = self._collectors_config.get("grafana", {})
        if grafana_config.get("enabled", False):
            results["grafana"] = await self.collect_grafana_annotations(grafana_config)

        docker_config = self._collectors_config.get("docker", {})
        if docker_config.get("enabled", True):
            results["docker"] = await self.collect_docker_stats()

        systemd_config = self._collectors_config.get("systemd", {})
        if systemd_config.get("enabled", False):
            results["systemd"] = self.collect_systemd_logs(systemd_config)

        file_config = self._collectors_config.get("file_logs", {})
        if file_config.get("enabled", True):
            results["file_logs"] = self.collect_file_logs(file_config)

        return results

    async def collect_prometheus_metrics(
        self, config: dict[str, Any], query: str | None = None,
    ) -> list[dict[str, Any]]:
        """Collect metrics from Prometheus API."""
        base_url = config.get("url", "http://localhost:9090")
        results = []

        queries = [
            ("cpu_usage", '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)'),
            ("memory_usage", '(1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)) * 100'),
            ("disk_usage", '(1 - (node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})) * 100'),
            ("http_requests_rate", 'sum(rate(http_requests_total[5m]))'),
            ("http_error_rate", 'sum(rate(http_requests_total{status=~"5.."}[5m]))'),
        ]

        if query:
            queries = [("custom_query", query)]

        try:
            async with aiohttp.ClientSession() as session:
                for name, prom_query in queries:
                    try:
                        async with session.get(
                            f"{base_url}/api/v1/query",
                            params={"query": prom_query},
                            timeout=aiohttp.ClientTimeout(total=10),
                        ) as resp:
                            if resp.status == 200:
                                data = await resp.json()
                                if data.get("status") == "success":
                                    for result in data.get("data", {}).get("result", []):
                                        value = float(result.get("value", [0, 0])[1])
                                        results.append({
                                            "metric_name": name,
                                            "value": value,
                                            "labels": result.get("metric", {}),
                                            "timestamp": datetime.utcnow().isoformat(),
                                        })
                            else:
                                logger.warning(
                                    "Prometheus query '%s' failed: HTTP %d",
                                    name, resp.status,
                                )
                    except Exception as e:
                        logger.warning("Prometheus query '%s' error: %s", name, e)

        except Exception as e:
            logger.error("Prometheus collection failed: %s", e)

        return results

    async def collect_grafana_annotations(
        self, config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Collect annotations from Grafana API."""
        base_url = config.get("url", "http://localhost:3000")
        api_key = config.get("api_key", "")

        if not api_key:
            logger.warning("Grafana API key not configured")
            return []

        headers = {"Authorization": f"Bearer {api_key}"}
        results = []

        try:
            async with aiohttp.ClientSession() as session:
                # Get annotations from the last hour
                from datetime import timedelta
                since = int((datetime.utcnow() - timedelta(hours=1)).timestamp() * 1000)
                async with session.get(
                    f"{base_url}/api/annotations",
                    params={"from": since},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status == 200:
                        annotations = await resp.json()
                        for ann in annotations:
                            results.append({
                                "id": ann.get("id"),
                                "text": ann.get("text", ""),
                                "tags": ann.get("tags", []),
                                "time": ann.get("time"),
                                "dashboard_id": ann.get("dashboardId"),
                            })
                    else:
                        logger.warning("Grafana annotations failed: HTTP %d", resp.status)

        except Exception as e:
            logger.error("Grafana collection failed: %s", e)

        return results

    async def collect_docker_stats(self) -> list[dict[str, Any]]:
        """Collect stats from running Docker containers."""
        client = self._get_docker_client()
        if not client:
            return []

        import asyncio
        results = []

        def _sync_collect():
            containers = client.containers.list()
            stats_list = []
            for container in containers:
                try:
                    stats = container.stats(stream=False)
                    # Calculate CPU percentage
                    cpu_delta = (
                        stats["cpu_stats"]["cpu_usage"]["total_usage"]
                        - stats["precpu_stats"]["cpu_usage"]["total_usage"]
                    )
                    system_delta = (
                        stats["cpu_stats"]["system_cpu_usage"]
                        - stats["precpu_stats"]["system_cpu_usage"]
                    )
                    cpu_percent = 0.0
                    if system_delta > 0:
                        cpu_percent = (cpu_delta / system_delta) * 100.0

                    # Memory
                    mem_usage = stats["memory_stats"].get("usage", 0)
                    mem_limit = stats["memory_stats"].get("limit", 1)
                    mem_percent = (mem_usage / mem_limit) * 100.0

                    stats_list.append({
                        "container_name": container.name,
                        "container_id": container.short_id,
                        "status": container.status,
                        "cpu_percent": round(cpu_percent, 2),
                        "memory_usage_mb": round(mem_usage / (1024 * 1024), 2),
                        "memory_limit_mb": round(mem_limit / (1024 * 1024), 2),
                        "memory_percent": round(mem_percent, 2),
                        "network_rx_bytes": stats.get("networks", {}).get("eth0", {}).get("rx_bytes", 0),
                        "network_tx_bytes": stats.get("networks", {}).get("eth0", {}).get("tx_bytes", 0),
                    })
                except Exception as e:
                    logger.warning("Failed to get stats for %s: %s", container.name, e)
            return stats_list

        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(None, _sync_collect)
        return results

    def collect_systemd_logs(
        self, config: dict[str, Any], unit: str | None = None,
    ) -> list[dict[str, Any]]:
        """Collect logs from systemd journal."""
        units = config.get("units", [])
        if unit:
            units = [unit]

        results = []
        for svc in units:
            try:
                proc = subprocess.run(
                    [
                        "journalctl", "-u", svc,
                        "--since", "1 hour ago",
                        "--no-pager", "-o", "json",
                        "-n", "100",
                    ],
                    capture_output=True, text=True, timeout=15,
                )
                if proc.returncode == 0:
                    for line in proc.stdout.strip().split("\n"):
                        if line.strip():
                            try:
                                import json
                                entry = json.loads(line)
                                results.append({
                                    "unit": svc,
                                    "message": entry.get("MESSAGE", ""),
                                    "priority": entry.get("PRIORITY", ""),
                                    "timestamp": entry.get("__REALTIME_TIMESTAMP", ""),
                                    "pid": entry.get("_PID", ""),
                                })
                            except json.JSONDecodeError:
                                results.append({
                                    "unit": svc,
                                    "message": line,
                                    "priority": "",
                                    "timestamp": "",
                                })
            except FileNotFoundError:
                logger.warning("journalctl not found")
                break
            except Exception as e:
                logger.warning("Failed to collect systemd logs for %s: %s", svc, e)

        return results

    def collect_file_logs(
        self, config: dict[str, Any], target: str | None = None,
    ) -> list[dict[str, Any]]:
        """Collect recent entries from log files."""
        paths = config.get("paths", [])
        results = []

        for log_path in paths:
            if target and target not in log_path:
                continue
            try:
                proc = subprocess.run(
                    ["tail", "-n", "50", log_path],
                    capture_output=True, text=True, timeout=10,
                )
                if proc.returncode == 0:
                    for line in proc.stdout.strip().split("\n"):
                        if line.strip():
                            results.append({
                                "source": log_path,
                                "message": line.strip(),
                            })
            except FileNotFoundError:
                logger.warning("Log file not found: %s", log_path)
            except Exception as e:
                logger.warning("Failed to read log %s: %s", log_path, e)

        return results

    async def collect_logs(self, target_name: str) -> list[dict[str, Any]]:
        """Collect logs for a specific target from all configured sources."""
        logs = []

        systemd_config = self._collectors_config.get("systemd", {})
        if systemd_config.get("enabled", False):
            logs.extend(self.collect_systemd_logs(systemd_config, unit=target_name))

        file_config = self._collectors_config.get("file_logs", {})
        if file_config.get("enabled", True):
            logs.extend(self.collect_file_logs(file_config, target=target_name))

        return logs
