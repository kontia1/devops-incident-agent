"""LLM-powered root cause analysis. Gathers context from logs, metrics, and recent changes."""

import logging
import time
from typing import Any

from .collector import Collector
from .database import Database
from .detector import Anomaly

logger = logging.getLogger(__name__)


class Diagnosis:
    """A diagnosis result from the LLM analyzer."""

    def __init__(
        self,
        root_cause: str,
        confidence: str,
        contributing_factors: list[str],
        recommended_actions: list[dict[str, Any]],
        explanation: str,
        token_usage: dict[str, int] | None = None,
    ):
        self.root_cause = root_cause
        self.confidence = confidence  # high, medium, low
        self.contributing_factors = contributing_factors
        self.recommended_actions = recommended_actions
        self.explanation = explanation
        self.token_usage = token_usage or {}
        self.timestamp = time.time()

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_cause": self.root_cause,
            "confidence": self.confidence,
            "contributing_factors": self.contributing_factors,
            "recommended_actions": self.recommended_actions,
            "explanation": self.explanation,
            "token_usage": self.token_usage,
            "timestamp": self.timestamp,
        }


class Diagnoser:
    """LLM-powered root cause analysis.

    Collects context from multiple sources (logs, metrics, recent changes),
    then uses an LLM to diagnose the root cause and recommend actions.
    """

    DIAGNOSIS_PROMPT = """You are a DevOps incident diagnosis agent. Analyze the following incident data and provide a root cause analysis.

## Incident Details
- Target: {target_name} ({target_type})
- Anomaly Type: {anomaly_type}
- Severity: {severity}
- Description: {description}

## Current Metrics
{metrics}

## Recent Log Entries
{logs}

## Recent Changes/Deployments
{changes}

## Historical Context
{history}

Based on this information, provide a diagnosis in the following JSON format:
{{
    "root_cause": "Brief description of the most likely root cause",
    "confidence": "high|medium|low",
    "contributing_factors": ["factor1", "factor2"],
    "recommended_actions": [
        {{"action": "action_type", "target": "target_name", "reason": "why this action"}}
    ],
    "explanation": "Detailed explanation of the diagnosis and reasoning"
}}

Be specific and actionable. Only recommend actions from this list: restart_service, clear_cache, scale_up, rollback_deployment, rotate_logs, restart_container, restart_pod, flush_dns, kill_process."""

    def __init__(self, config: dict[str, Any], db: Database | None = None, collector: Collector | None = None):
        self._config = config
        self._db = db
        self._collector = collector
        self._llm_client = None
        self._llm_config = config.get("llm", {})

    def _get_llm_client(self):
        """Lazy-initialize the LLM client."""
        if self._llm_client is None:
            from openai import OpenAI
            import os
            api_key = self._llm_config.get("api_key") or os.environ.get("OPENAI_API_KEY")
            base_url = self._llm_config.get("base_url") or os.environ.get("OPENAI_BASE_URL")
            if not api_key:
                logger.error("No OpenAI API key configured")
                return None
            kwargs = {"api_key": api_key}
            if base_url:
                kwargs["base_url"] = base_url
            self._llm_client = OpenAI(**kwargs)
        return self._llm_client

    async def diagnose(self, anomaly: Anomaly) -> Diagnosis | None:
        """Diagnose root cause for an anomaly using LLM analysis."""
        if not self._llm_config.get("enabled", True):
            logger.info("LLM diagnosis disabled, skipping")
            return None

        # Gather context
        context = await self._gather_context(anomaly)

        # Build prompt
        prompt = self.DIAGNOSIS_PROMPT.format(
            target_name=anomaly.target_name,
            target_type=anomaly.target_type,
            anomaly_type=anomaly.anomaly_type,
            severity=anomaly.severity,
            description=anomaly.description,
            metrics=self._format_metrics(context.get("metrics", {})),
            logs=self._format_logs(context.get("logs", [])),
            changes=self._format_changes(context.get("changes", [])),
            history=self._format_history(context.get("history", [])),
        )

        # Call LLM
        try:
            import json
            client = self._get_llm_client()
            if not client:
                return None

            response = client.chat.completions.create(
                model=self._llm_config.get("model", "gpt-4"),
                messages=[
                    {"role": "system", "content": "You are a DevOps incident diagnosis expert. Always respond with valid JSON."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=self._llm_config.get("max_tokens", 2048),
                temperature=self._llm_config.get("temperature", 0.2),
            )

            # Track token usage
            token_usage = {}
            if response.usage:
                token_usage = {
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                }
                if self._db:
                    self._db.record_token_usage({
                        "operation": "diagnosis",
                        "model": self._llm_config.get("model", "gpt-4"),
                        **token_usage,
                    })

            # Parse response
            content = response.choices[0].message.content
            # Extract JSON from response (handle markdown code blocks)
            if "```json" in content:
                content = content.split("```json")[1].split("```")[0].strip()
            elif "```" in content:
                content = content.split("```")[1].split("```")[0].strip()

            data = json.loads(content)
            return Diagnosis(
                root_cause=data.get("root_cause", "Unknown"),
                confidence=data.get("confidence", "low"),
                contributing_factors=data.get("contributing_factors", []),
                recommended_actions=data.get("recommended_actions", []),
                explanation=data.get("explanation", ""),
                token_usage=token_usage,
            )
        except Exception as e:
            logger.error("LLM diagnosis failed: %s", e)
            return None

    async def _gather_context(self, anomaly: Anomaly) -> dict[str, Any]:
        """Gather diagnostic context from multiple sources."""
        context: dict[str, Any] = {
            "metrics": {},
            "logs": [],
            "changes": [],
            "history": [],
        }

        # Get metrics from database
        if self._db:
            from datetime import datetime, timedelta
            since = datetime.utcnow() - timedelta(hours=1)
            metrics_data = self._db.get_metrics(
                anomaly.target_name, since=since, limit=100
            )
            context["metrics"] = self._aggregate_metrics(metrics_data)

            # Get recent incidents for this target
            incidents = self._db.list_incidents(limit=10)
            context["history"] = [
                i for i in incidents if i.get("target_name") == anomaly.target_name
            ][:5]

        # Collect logs if collector is available
        if self._collector:
            try:
                logs = await self._collector.collect_logs(anomaly.target_name)
                context["logs"] = logs[:50]  # Last 50 log entries
            except Exception as e:
                logger.warning("Failed to collect logs: %s", e)

        return context

    def _aggregate_metrics(self, metrics_data: list[dict]) -> dict[str, Any]:
        """Aggregate metrics data for context."""
        if not metrics_data:
            return {}

        aggregated = {}
        for m in metrics_data:
            name = m.get("metric_name", "unknown")
            value = m.get("metric_value", 0)
            if name not in aggregated:
                aggregated[name] = {"values": [], "latest": value}
            aggregated[name]["values"].append(value)
            aggregated[name]["latest"] = value

        # Calculate stats
        result = {}
        for name, data in aggregated.items():
            values = data["values"]
            result[name] = {
                "latest": data["latest"],
                "average": round(sum(values) / len(values), 2),
                "min": round(min(values), 2),
                "max": round(max(values), 2),
                "count": len(values),
            }
        return result

    @staticmethod
    def _format_metrics(metrics: dict[str, Any]) -> str:
        """Format metrics for the LLM prompt."""
        if not metrics:
            return "No metrics available."
        lines = []
        for name, stats in metrics.items():
            if isinstance(stats, dict):
                lines.append(f"- {name}: latest={stats.get('latest', 'N/A')}, "
                           f"avg={stats.get('average', 'N/A')}, "
                           f"min={stats.get('min', 'N/A')}, "
                           f"max={stats.get('max', 'N/A')}")
            else:
                lines.append(f"- {name}: {stats}")
        return "\n".join(lines) if lines else "No metrics available."

    @staticmethod
    def _format_logs(logs: list[Any]) -> str:
        """Format log entries for the LLM prompt."""
        if not logs:
            return "No recent logs available."
        lines = []
        for log in logs[:20]:
            if isinstance(log, dict):
                lines.append(f"[{log.get('timestamp', '?')}] {log.get('level', 'INFO')}: {log.get('message', str(log))}")
            else:
                lines.append(str(log))
        return "\n".join(lines) if lines else "No recent logs available."

    @staticmethod
    def _format_changes(changes: list[dict]) -> str:
        """Format recent changes for the LLM prompt."""
        if not changes:
            return "No recent changes recorded."
        lines = []
        for c in changes[:10]:
            lines.append(f"- {c.get('timestamp', '?')}: {c.get('description', str(c))}")
        return "\n".join(lines)

    @staticmethod
    def _format_history(history: list[dict]) -> str:
        """Format historical incidents for the LLM prompt."""
        if not history:
            return "No historical incidents for this target."
        lines = []
        for h in history[:5]:
            lines.append(f"- [{h.get('severity', '?')}] {h.get('title', 'Unknown')}: {h.get('resolution', 'N/A')}")
        return "\n".join(lines)
