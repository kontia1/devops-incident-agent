"""LLM-powered runbook generation from resolved incidents."""

import json
import logging
from typing import Any

from .database import Database

logger = logging.getLogger(__name__)


class RunbookGenerator:
    """Generates runbooks from resolved incidents using LLM analysis.

    Analyzes incident history, timeline, actions taken, and outcomes
    to produce reusable operational runbooks.
    """

    RUNBOOK_PROMPT = """You are a DevOps runbook author. Based on the following resolved incident data, generate a comprehensive runbook that can be used to handle similar incidents in the future.

## Incident Details
- ID: {incident_id}
- Title: {title}
- Severity: {severity}
- Duration: {duration} minutes
- Root Cause: {root_cause}
- Resolution: {resolution}

## Timeline of Events
{timeline}

## Actions Taken
{actions}

## Diagnosis Details
{diagnosis}

Generate a runbook in the following JSON format:
{{
    "title": "Runbook: [Descriptive Title]",
    "overview": "Brief description of what this runbook covers",
    "severity": "critical|warning|info",
    "symptoms": ["symptom1", "symptom2"],
    "prerequisites": ["prerequisite1", "prerequisite2"],
    "diagnostic_steps": [
        {{"step": 1, "action": "What to check", "command": "command to run (optional)", "expected": "What you expect to see"}}
    ],
    "mitigation_steps": [
        {{"step": 1, "action": "What to do", "command": "command to run (optional)", "notes": "Important notes"}}
    ],
    "verification_steps": [
        {{"step": 1, "action": "How to verify the fix", "command": "command to run (optional)"}}
    ],
    "prevention_measures": ["measure1", "measure2"],
    "escalation_criteria": "When to escalate to the next level",
    "related_runbooks": ["list any related runbook topics"]
}}

Make the runbook actionable, specific, and reusable. Include actual commands where applicable."""

    POSTMORTEM_PROMPT = """You are a DevOps post-mortem author. Based on the following incident data, generate a professional post-mortem document.

## Incident Details
- ID: {incident_id}
- Title: {title}
- Severity: {severity}
- Duration: {duration} minutes
- Root Cause: {root_cause}
- Resolution: {resolution}

## Timeline
{timeline}

## Actions Taken
{actions}

Generate a post-mortem in the following JSON format:
{{
    "title": "Post-Mortem: [Incident Title]",
    "date": "[current date]",
    "duration_minutes": {duration},
    "severity": "{severity}",
    "impact": "Description of the impact on users/services",
    "summary": "Brief executive summary",
    "root_cause_analysis": "Detailed root cause analysis",
    "timeline_summary": "Narrative summary of the incident timeline",
    "what_went_well": ["item1", "item2"],
    "what_went_wrong": ["item1", "item2"],
    "where_we_got_lucky": ["item1"],
    "lessons_learned": ["lesson1", "lesson2"],
    "action_items": [
        {{"action": "What to do", "owner": "Who should do it", "priority": "P1|P2|P3", "due": "When"}}
    ],
    "prevention_measures": ["measure1", "measure2"]
}}

Be honest, thorough, and focus on systemic improvements rather than blame."""

    def __init__(self, config: dict[str, Any], db: Database):
        self._config = config
        self._db = db
        self._llm_config = config.get("llm", {})
        self._llm_client = None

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

    def generate_runbook(self, incident_id: str) -> dict[str, Any] | None:
        """Generate a runbook from a resolved incident."""
        incident = self._db.get_incident(incident_id)
        if not incident:
            logger.error("Incident not found: %s", incident_id)
            return None

        if incident.get("status") not in ("resolved", "post_mortem"):
            logger.warning("Incident %s is not resolved, cannot generate runbook", incident_id)
            return None

        # Gather data
        timeline = self._db.get_timeline(incident_id)
        actions = self._db.get_actions(incident_id)

        # Build prompt
        prompt = self.RUNBOOK_PROMPT.format(
            incident_id=incident_id,
            title=incident.get("title", "Unknown"),
            severity=incident.get("severity", "unknown"),
            duration=self._calculate_duration(
                incident.get("opened_at"), incident.get("resolved_at")
            ),
            root_cause=incident.get("diagnosis", "Not determined"),
            resolution=incident.get("resolution", "Not documented"),
            timeline=self._format_timeline(timeline),
            actions=self._format_actions(actions),
            diagnosis=incident.get("diagnosis", "Not available"),
        )

        # Call LLM
        try:
            client = self._get_llm_client()
            if not client:
                return None

            response = client.chat.completions.create(
                model=self._llm_config.get("model", "gpt-4"),
                messages=[
                    {"role": "system", "content": "You are a DevOps runbook author. Always respond with valid JSON."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=self._llm_config.get("max_tokens", 2048),
                temperature=self._llm_config.get("temperature", 0.2),
            )

            # Track token usage
            if response.usage and self._db:
                self._db.record_token_usage({
                    "operation": "runbook_generation",
                    "model": self._llm_config.get("model", "gpt-4"),
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                })

            content = response.choices[0].message.content
            return self._parse_json_response(content)

        except Exception as e:
            logger.error("Runbook generation failed: %s", e)
            return None

    def generate_post_mortem(self, incident_id: str) -> dict[str, Any] | None:
        """Generate a post-mortem document from a resolved incident."""
        incident = self._db.get_incident(incident_id)
        if not incident:
            logger.error("Incident not found: %s", incident_id)
            return None

        timeline = self._db.get_timeline(incident_id)
        actions = self._db.get_actions(incident_id)

        prompt = self.POSTMORTEM_PROMPT.format(
            incident_id=incident_id,
            title=incident.get("title", "Unknown"),
            severity=incident.get("severity", "unknown"),
            duration=self._calculate_duration(
                incident.get("opened_at"), incident.get("resolved_at")
            ),
            root_cause=incident.get("diagnosis", "Not determined"),
            resolution=incident.get("resolution", "Not documented"),
            timeline=self._format_timeline(timeline),
            actions=self._format_actions(actions),
        )

        try:
            client = self._get_llm_client()
            if not client:
                return None

            response = client.chat.completions.create(
                model=self._llm_config.get("model", "gpt-4"),
                messages=[
                    {"role": "system", "content": "You are a DevOps post-mortem author. Always respond with valid JSON."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=self._llm_config.get("max_tokens", 2048),
                temperature=self._llm_config.get("temperature", 0.2),
            )

            if response.usage and self._db:
                self._db.record_token_usage({
                    "operation": "postmortem_generation",
                    "model": self._llm_config.get("model", "gpt-4"),
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                })

            content = response.choices[0].message.content
            return self._parse_json_response(content)

        except Exception as e:
            logger.error("Post-mortem generation failed: %s", e)
            return None

    def list_runbook_templates(self) -> list[dict[str, Any]]:
        """List available runbook templates from past incidents."""
        incidents = self._db.list_incidents(status="resolved", limit=100)
        templates = []
        seen_types = set()
        for inc in incidents:
            key = (inc.get("target_type", ""), inc.get("title", "").split(":")[0])
            if key not in seen_types:
                seen_types.add(key)
                templates.append({
                    "incident_id": inc["id"],
                    "title": inc.get("title", ""),
                    "severity": inc.get("severity", ""),
                    "target_type": inc.get("target_type", ""),
                    "opened_at": inc.get("opened_at"),
                })
        return templates

    @staticmethod
    def _parse_json_response(content: str) -> dict[str, Any]:
        """Parse JSON from LLM response, handling markdown code blocks."""
        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()
        return json.loads(content)

    @staticmethod
    def _format_timeline(timeline: list[dict]) -> str:
        """Format timeline for the LLM prompt."""
        if not timeline:
            return "No timeline events recorded."
        lines = []
        for t in timeline:
            lines.append(
                f"- [{t.get('created_at', '?')}] {t.get('event_type', 'event')}: "
                f"{t.get('description', '')}"
            )
        return "\n".join(lines)

    @staticmethod
    def _format_actions(actions: list[dict]) -> str:
        """Format actions for the LLM prompt."""
        if not actions:
            return "No actions recorded."
        lines = []
        for a in actions:
            status = "SUCCESS" if a.get("success") else "FAILED"
            lines.append(
                f"- [{status}] {a.get('action_type', 'unknown')} on {a.get('target', 'N/A')}: "
                f"{a.get('result', '')}"
            )
        return "\n".join(lines)

    @staticmethod
    def _calculate_duration(opened: str | None, resolved: str | None) -> str:
        """Calculate incident duration as a string."""
        if not opened or not resolved:
            return "unknown"
        try:
            from datetime import datetime
            if isinstance(opened, str):
                opened_dt = datetime.fromisoformat(opened)
            else:
                opened_dt = opened
            if isinstance(resolved, str):
                resolved_dt = datetime.fromisoformat(resolved)
            else:
                resolved_dt = resolved
            delta = resolved_dt - opened_dt
            return str(round(delta.total_seconds() / 60, 1))
        except Exception:
            return "unknown"
