"""Multi-channel alerting: webhook, Slack, PagerDuty, email. Escalation rules."""

import json
import logging
import smtplib
from email.mime.text import MIMEText
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


class Alert:
    """An alert to be dispatched."""

    def __init__(
        self,
        title: str,
        message: str,
        severity: str,
        incident_id: str | None = None,
        target_name: str = "",
        metadata: dict[str, Any] | None = None,
    ):
        self.title = title
        self.message = message
        self.severity = severity
        self.incident_id = incident_id
        self.target_name = target_name
        self.metadata = metadata or {}


class Alerter:
    """Multi-channel alert dispatcher.

    Supports Slack webhooks, PagerDuty events, email (SMTP),
    and generic webhooks. Applies escalation rules based on severity
    and incident duration.
    """

    def __init__(self, config: dict[str, Any]):
        self._alerting_config = config.get("alerting", {})
        self._min_severity = self._alerting_config.get("min_severity", "warning")
        self._escalation_rules = self._alerting_config.get("escalation", [])

    def should_alert(self, severity: str) -> bool:
        """Check if an alert should be sent based on minimum severity."""
        return SEVERITY_ORDER.get(severity, 99) <= SEVERITY_ORDER.get(self._min_severity, 0)

    async def send_alert(self, alert: Alert) -> dict[str, bool]:
        """Send alert through configured channels.

        Returns a dict mapping channel names to success/failure.
        """
        if not self.should_alert(alert.severity):
            logger.debug(
                "Alert severity '%s' below minimum '%s', skipping",
                alert.severity, self._min_severity,
            )
            return {}

        # Determine channels based on severity and escalation rules
        channels = self._get_channels_for_severity(alert.severity)
        if not channels:
            # Use all enabled channels
            channels = self._get_enabled_channels()

        results = {}
        for channel in channels:
            try:
                handler = getattr(self, f"_send_{channel}", None)
                if handler:
                    success = await handler(alert)
                    results[channel] = success
                else:
                    logger.warning("Unknown alert channel: %s", channel)
                    results[channel] = False
            except Exception as e:
                logger.error("Failed to send alert via %s: %s", channel, e)
                results[channel] = False

        return results

    def _get_channels_for_severity(self, severity: str) -> list[str]:
        """Get alert channels for a given severity based on escalation rules."""
        for rule in self._escalation_rules:
            if rule.get("severity") == severity:
                return rule.get("channels", [])
        return []

    def _get_enabled_channels(self) -> list[str]:
        """Get all enabled alert channels."""
        channels = []
        channel_configs = self._alerting_config
        for name in ("slack", "pagerduty", "email", "webhook"):
            if channel_configs.get(name, {}).get("enabled", False):
                channels.append(name)
        return channels

    async def _send_slack(self, alert: Alert) -> bool:
        """Send alert to Slack via webhook."""
        slack_config = self._alerting_config.get("slack", {})
        webhook_url = slack_config.get("webhook_url", "")
        if not webhook_url:
            logger.warning("Slack webhook URL not configured")
            return False

        color = {"critical": "#FF0000", "warning": "#FFA500", "info": "#36A64F"}.get(
            alert.severity, "#808080"
        )

        payload = {
            "attachments": [{
                "color": color,
                "title": alert.title,
                "text": alert.message,
                "fields": [
                    {"title": "Severity", "value": alert.severity.upper(), "short": True},
                    {"title": "Target", "value": alert.target_name or "N/A", "short": True},
                ],
                "footer": "DevOps Incident Agent",
            }]
        }

        if alert.incident_id:
            payload["attachments"][0]["fields"].append(
                {"title": "Incident ID", "value": alert.incident_id, "short": True}
            )

        channel = slack_config.get("channel")
        if channel:
            payload["channel"] = channel

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    webhook_url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status == 200:
                        logger.info("Slack alert sent: %s", alert.title)
                        return True
                    else:
                        logger.error("Slack alert failed: HTTP %d", resp.status)
                        return False
        except Exception as e:
            logger.error("Slack alert exception: %s", e)
            return False

    async def _send_pagerduty(self, alert: Alert) -> bool:
        """Send alert to PagerDuty Events API v2."""
        pd_config = self._alerting_config.get("pagerduty", {})
        routing_key = pd_config.get("routing_key", "")
        if not routing_key:
            logger.warning("PagerDuty routing key not configured")
            return False

        severity_map = {"critical": "critical", "warning": "warning", "info": "info"}
        event_action = "trigger"

        payload = {
            "routing_key": routing_key,
            "event_action": event_action,
            "payload": {
                "summary": f"[{alert.severity.upper()}] {alert.title}: {alert.message[:200]}",
                "severity": severity_map.get(alert.severity, "info"),
                "source": alert.target_name or "devops-incident-agent",
                "component": alert.target_name,
                "group": "infrastructure",
                "custom_details": alert.metadata,
            },
        }

        if alert.incident_id:
            payload["dedup_key"] = alert.incident_id

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    "https://events.pagerduty.com/v2/enqueue",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status in (200, 201, 202):
                        logger.info("PagerDuty alert sent: %s", alert.title)
                        return True
                    else:
                        logger.error("PagerDuty alert failed: HTTP %d", resp.status)
                        return False
        except Exception as e:
            logger.error("PagerDuty alert exception: %s", e)
            return False

    async def _send_email(self, alert: Alert) -> bool:
        """Send alert via SMTP email."""
        email_config = self._alerting_config.get("email", {})
        smtp_host = email_config.get("smtp_host", "")
        smtp_port = email_config.get("smtp_port", 587)
        smtp_user = email_config.get("smtp_user", "")
        smtp_pass = email_config.get("smtp_password", "")
        from_addr = email_config.get("from_addr", "")
        to_addr = email_config.get("to_addr", "")

        if not all([smtp_host, smtp_user, smtp_pass, from_addr, to_addr]):
            logger.warning("Email configuration incomplete")
            return False

        subject = f"[{alert.severity.upper()}] {alert.title}"
        body = (
            f"Severity: {alert.severity.upper()}\n"
            f"Target: {alert.target_name or 'N/A'}\n"
            f"Incident ID: {alert.incident_id or 'N/A'}\n\n"
            f"Details:\n{alert.message}\n"
        )

        if alert.metadata:
            body += f"\nMetadata:\n{json.dumps(alert.metadata, indent=2)}\n"

        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = to_addr

        try:
            import asyncio
            loop = asyncio.get_event_loop()

            def _send_sync():
                with smtplib.SMTP(smtp_host, smtp_port) as server:
                    server.starttls()
                    server.login(smtp_user, smtp_pass)
                    server.sendmail(from_addr, [to_addr], msg.as_string())

            await loop.run_in_executor(None, _send_sync)
            logger.info("Email alert sent: %s", alert.title)
            return True
        except Exception as e:
            logger.error("Email alert exception: %s", e)
            return False

    async def _send_webhook(self, alert: Alert) -> bool:
        """Send alert to a generic webhook endpoint."""
        webhook_config = self._alerting_config.get("webhook", {})
        url = webhook_config.get("url", "")
        if not url:
            logger.warning("Webhook URL not configured")
            return False

        payload = {
            "title": alert.title,
            "message": alert.message,
            "severity": alert.severity,
            "incident_id": alert.incident_id,
            "target_name": alert.target_name,
            "metadata": alert.metadata,
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if 200 <= resp.status < 300:
                        logger.info("Webhook alert sent: %s", alert.title)
                        return True
                    else:
                        logger.error("Webhook alert failed: HTTP %d", resp.status)
                        return False
        except Exception as e:
            logger.error("Webhook alert exception: %s", e)
            return False
