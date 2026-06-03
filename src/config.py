"""Configuration loader for DevOps Incident Agent.

Supports YAML config files with environment variable overrides.
Environment variables take precedence over file-based configuration.
"""

import logging
import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Default configuration values
DEFAULTS = {
    "agent": {
        "interval": 30,
        "dry_run": False,
        "max_concurrent_incidents": 50,
        "log_level": "INFO",
    },
    "llm": {
        "enabled": True,
        "model": "gpt-4",
        "max_tokens": 2048,
        "temperature": 0.2,
        "track_tokens": True,
    },
    "thresholds": {
        "cpu_percent": 85.0,
        "memory_percent": 90.0,
        "disk_percent": 85.0,
        "response_time_ms": 5000,
        "error_rate_percent": 5.0,
    },
    "database": {
        "path": "data/incidents.db",
        "retention_days": 90,
    },
    "alerting": {
        "min_severity": "warning",
    },
    "healing": {
        "allowed_actions": [
            "restart_service",
            "clear_cache",
            "scale_up",
            "rollback_deployment",
            "rotate_logs",
            "restart_container",
        ],
    },
}


class Config:
    """Centralized configuration management.

    Loads from YAML file, then overlays environment variables.
    Dot-notation access: config.get('llm.model')
    """

    def __init__(self, config_path: str | None = None):
        load_dotenv()
        self._data: dict[str, Any] = {}
        self._load_defaults()
        if config_path:
            self._load_yaml(config_path)
        self._apply_env_overrides()

    def _load_defaults(self):
        """Load default configuration."""
        self._data = self._deep_copy(DEFAULTS)

    def _load_yaml(self, path: str):
        """Load and merge YAML configuration file."""
        config_file = Path(path)
        if not config_file.exists():
            logger.warning("Config file not found: %s, using defaults", path)
            return
        with open(config_file) as f:
            user_config = yaml.safe_load(f) or {}
        self._data = self._deep_merge(self._data, user_config)
        logger.info("Loaded config from %s", path)

    def _apply_env_overrides(self):
        """Apply environment variable overrides."""
        env_map = {
            "OPENAI_API_KEY": "llm.api_key",
            "OPENAI_BASE_URL": "llm.base_url",
            "OPENAI_MODEL": "llm.model",
            "AGENT_INTERVAL": "agent.interval",
            "AGENT_DRY_RUN": "agent.dry_run",
            "AGENT_LOG_LEVEL": "agent.log_level",
            "SLACK_WEBHOOK_URL": "alerting.slack.webhook_url",
            "PAGERDUTY_ROUTING_KEY": "alerting.pagerduty.routing_key",
            "SMTP_HOST": "alerting.email.smtp_host",
            "SMTP_PORT": "alerting.email.smtp_port",
            "SMTP_USER": "alerting.email.smtp_user",
            "SMTP_PASSWORD": "alerting.email.smtp_password",
            "ALERT_EMAIL_FROM": "alerting.email.from_addr",
            "ALERT_EMAIL_TO": "alerting.email.to_addr",
            "ALERT_WEBHOOK_URL": "alerting.webhook.url",
            "PROMETHEUS_URL": "collectors.prometheus.url",
            "GRAFANA_URL": "collectors.grafana.url",
            "GRAFANA_API_KEY": "collectors.grafana.api_key",
            "DATABASE_PATH": "database.path",
        }
        for env_var, config_key in env_map.items():
            value = os.environ.get(env_var)
            if value is not None:
                # Type coercion
                if config_key.endswith((".port", ".interval", ".retention_days")):
                    value = int(value)
                elif config_key.endswith(("_percent", ".temperature")):
                    value = float(value)
                elif config_key.endswith((".dry_run", ".enabled")):
                    value = value.lower() in ("true", "1", "yes")
                self._set_nested(config_key, value)
                logger.debug("Env override: %s -> %s", env_var, config_key)

    def get(self, key: str, default: Any = None) -> Any:
        """Get config value by dot-notation key."""
        keys = key.split(".")
        node = self._data
        for k in keys:
            if isinstance(node, dict):
                node = node.get(k)
            else:
                return default
            if node is None:
                return default
        return node

    def set(self, key: str, value: Any):
        """Set config value by dot-notation key."""
        self._set_nested(key, value)

    def _set_nested(self, key: str, value: Any):
        """Set a nested dictionary value using dot notation."""
        keys = key.split(".")
        node = self._data
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = value

    @staticmethod
    def _deep_copy(obj: dict) -> dict:
        """Deep copy a dictionary."""
        import copy
        return copy.deepcopy(obj)

    @staticmethod
    def _deep_merge(base: dict, override: dict) -> dict:
        """Deep merge override into base dictionary."""
        result = base.copy()
        for key, value in override.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = Config._deep_merge(result[key], value)
            else:
                result[key] = value
        return result

    @property
    def data(self) -> dict[str, Any]:
        """Return full configuration data."""
        return self._data

    def __repr__(self) -> str:
        return f"Config(keys={list(self._data.keys())})"
