"""CLI interface for DevOps Incident Agent.

Subcommands:
  monitor  - Run the autonomous monitoring agent
  heal     - Execute a healing action on a target
  incident - Manage incidents (list, show, update, post-mortem)
  runbook  - Generate runbooks from resolved incidents
  analyze  - Run a diagnostic analysis on a target
  history  - View metrics, actions, and token usage history
"""

import asyncio
import json
import logging
import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.json import JSON

console = Console()


def setup_logging(level: str = "INFO"):
    """Configure logging."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def load_config(config_path: str | None = None) -> dict:
    """Load configuration from file and environment."""
    from .config import Config
    if not config_path:
        # Search for config file
        for candidate in ("config.yaml", "config.yml", "config/config.yaml"):
            if Path(candidate).exists():
                config_path = candidate
                break
    cfg = Config(config_path)
    return cfg.data


@click.group()
@click.option("--config", "-c", default=None, help="Path to config YAML file")
@click.option("--verbose", "-v", is_flag=True, help="Enable debug logging")
@click.pass_context
def main(ctx, config, verbose):
    """DevOps Incident Agent - Autonomous infrastructure monitoring and healing."""
    ctx.ensure_object(dict)
    level = "DEBUG" if verbose else "INFO"
    setup_logging(level)
    ctx.obj["config_path"] = config
    ctx.obj["config"] = load_config(config)


# ---------------------------------------------------------------------------
# monitor
# ---------------------------------------------------------------------------
@main.command()
@click.option("--interval", "-i", type=int, default=None, help="Polling interval in seconds")
@click.option("--once", is_flag=True, help="Run a single cycle and exit")
@click.option("--dry-run", is_flag=True, help="Diagnose and suggest but do not execute")
@click.pass_context
def monitor(ctx, interval, once, dry_run):
    """Start the autonomous monitoring agent."""
    config = ctx.obj["config"]
    if interval is not None:
        config.setdefault("agent", {})["interval"] = interval
    if dry_run:
        config.setdefault("agent", {})["dry_run"] = True

    from .agent import IncidentAgent

    async def _run():
        agent = IncidentAgent(config)
        if once:
            console.print("[bold]Running single monitoring cycle...[/bold]")
            result = await agent.run_once()
            console.print(JSON(json.dumps(result, indent=2, default=str)))
        else:
            console.print(Panel(
                "[bold green]DevOps Incident Agent[/bold green]\n"
                f"Interval: {config['agent']['interval']}s | "
                f"Dry Run: {config['agent']['dry_run']} | "
                f"LLM: {config.get('llm', {}).get('enabled', True)}",
                title="Starting Agent",
            ))
            await agent.start()

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[bold yellow]Agent stopped by user[/bold yellow]")


# ---------------------------------------------------------------------------
# heal
# ---------------------------------------------------------------------------
@main.command()
@click.argument("action", type=click.Choice([
    "restart_service", "clear_cache", "scale_up", "rollback_deployment",
    "rotate_logs", "restart_container", "restart_pod", "flush_dns", "kill_process",
]))
@click.argument("target")
@click.option("--dry-run", is_flag=True, help="Show what would be done without executing")
@click.option("--param", "-p", multiple=True, help="Extra params as key=value")
@click.pass_context
def heal(ctx, action, target, dry_run, param):
    """Execute a healing action on a target."""
    config = ctx.obj["config"]
    if dry_run:
        config.setdefault("agent", {})["dry_run"] = True

    from .database import Database
    from .healer import Healer

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    healer = Healer(config, db=db)

    # Parse extra params
    params = {"action": action, "target": target}
    for p in param:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k] = v

    async def _run():
        result = await healer.execute_action(action, target, params)
        if result.success:
            console.print(f"[bold green]SUCCESS[/bold green] {action} on {target}")
            if result.output:
                console.print(result.output)
        else:
            console.print(f"[bold red]FAILED[/bold red] {action} on {target}: {result.error}")

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# incident
# ---------------------------------------------------------------------------
@main.group()
def incident():
    """Manage incidents."""
    pass


@incident.command("list")
@click.option("--status", type=click.Choice(["open", "investigating", "mitigating", "resolved", "post_mortem"]))
@click.option("--severity", type=click.Choice(["critical", "warning", "info"]))
@click.option("--limit", "-n", default=20, help="Max incidents to show")
@click.pass_context
def incident_list(ctx, status, severity, limit):
    """List incidents."""
    config = ctx.obj["config"]
    from .database import Database
    from .incident_manager import IncidentManager

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    mgr = IncidentManager(db, config)
    incidents = mgr.list_incidents(status=status, severity=severity, limit=limit)

    if not incidents:
        console.print("[dim]No incidents found[/dim]")
        return

    table = Table(title="Incidents")
    table.add_column("ID", style="cyan")
    table.add_column("Title")
    table.add_column("Severity", style="bold")
    table.add_column("Status")
    table.add_column("Target")
    table.add_column("Opened")

    for inc in incidents:
        sev_style = {"critical": "bold red", "warning": "yellow", "info": "blue"}.get(
            inc.get("severity", ""), ""
        )
        table.add_row(
            inc.get("id", ""),
            inc.get("title", "")[:50],
            f"[{sev_style}]{inc.get('severity', '').upper()}[/{sev_style}]",
            inc.get("status", ""),
            inc.get("target_name", ""),
            str(inc.get("opened_at", ""))[:19],
        )

    console.print(table)


@incident.command("show")
@click.argument("incident_id")
@click.pass_context
def incident_show(ctx, incident_id):
    """Show incident details with timeline."""
    config = ctx.obj["config"]
    from .database import Database
    from .incident_manager import IncidentManager

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    mgr = IncidentManager(db, config)
    incident = mgr.get_incident(incident_id)

    if not incident:
        console.print(f"[bold red]Incident not found: {incident_id}[/bold red]")
        return

    console.print(Panel(
        f"[bold]{incident.get('title', '')}[/bold]\n"
        f"ID: {incident.get('id', '')}\n"
        f"Severity: {incident.get('severity', '').upper()}\n"
        f"Status: {incident.get('status', '')}\n"
        f"Target: {incident.get('target_name', '')} ({incident.get('target_type', '')})\n"
        f"Opened: {incident.get('opened_at', '')}\n"
        f"Resolved: {incident.get('resolved_at', 'N/A')}\n"
        f"Description: {incident.get('description', 'N/A')}\n"
        f"Diagnosis: {incident.get('diagnosis', 'N/A')}\n"
        f"Resolution: {incident.get('resolution', 'N/A')}",
        title=f"Incident {incident.get('id', '')}",
    ))

    # Timeline
    timeline = incident.get("timeline", [])
    if timeline:
        console.print("\n[bold]Timeline:[/bold]")
        for t in timeline:
            console.print(f"  [{t.get('created_at', '')}] {t.get('event_type', '')}: {t.get('description', '')}")


@incident.command("update")
@click.argument("incident_id")
@click.option("--status", type=click.Choice(["open", "investigating", "mitigating", "resolved", "post_mortem"]))
@click.option("--comment", "-m", default="", help="Status change comment")
@click.pass_context
def incident_update(ctx, incident_id, status, comment):
    """Update incident status."""
    config = ctx.obj["config"]
    from .database import Database
    from .incident_manager import IncidentManager

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    mgr = IncidentManager(db, config)

    if mgr.update_status(incident_id, status, comment):
        console.print(f"[green]Incident {incident_id} updated to {status}[/green]")
    else:
        console.print(f"[red]Failed to update incident {incident_id}[/red]")


@incident.command("post-mortem")
@click.argument("incident_id")
@click.option("--llm", is_flag=True, help="Use LLM to generate enhanced post-mortem")
@click.pass_context
def incident_postmortem(ctx, incident_id, llm):
    """Generate a post-mortem for a resolved incident."""
    config = ctx.obj["config"]
    from .database import Database
    from .incident_manager import IncidentManager
    from .runbook_generator import RunbookGenerator

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    mgr = IncidentManager(db, config)

    if llm:
        gen = RunbookGenerator(config, db)
        postmortem = gen.generate_post_mortem(incident_id)
        if postmortem:
            console.print(JSON(json.dumps(postmortem, indent=2, default=str)))
            return

    postmortem = mgr.generate_post_mortem(incident_id)
    if postmortem:
        console.print(JSON(json.dumps(postmortem, indent=2, default=str)))
    else:
        console.print(f"[red]Could not generate post-mortem for {incident_id}[/red]")


# ---------------------------------------------------------------------------
# runbook
# ---------------------------------------------------------------------------
@main.group()
def runbook():
    """Generate and manage runbooks."""
    pass


@runbook.command("generate")
@click.argument("incident_id")
@click.pass_context
def runbook_generate(ctx, incident_id):
    """Generate a runbook from a resolved incident using LLM."""
    config = ctx.obj["config"]
    from .database import Database
    from .runbook_generator import RunbookGenerator

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    gen = RunbookGenerator(config, db)

    console.print(f"[bold]Generating runbook for incident {incident_id}...[/bold]")
    runbook_data = gen.generate_runbook(incident_id)

    if runbook_data:
        console.print(JSON(json.dumps(runbook_data, indent=2, default=str)))
    else:
        console.print("[red]Failed to generate runbook. Check LLM configuration.[/red]")


@runbook.command("list")
@click.pass_context
def runbook_list(ctx):
    """List available runbook templates from past incidents."""
    config = ctx.obj["config"]
    from .database import Database
    from .runbook_generator import RunbookGenerator

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    gen = RunbookGenerator(config, db)
    templates = gen.list_runbook_templates()

    if not templates:
        console.print("[dim]No runbook templates available[/dim]")
        return

    table = Table(title="Available Runbook Templates")
    table.add_column("Incident ID", style="cyan")
    table.add_column("Title")
    table.add_column("Severity")
    table.add_column("Target Type")

    for t in templates:
        table.add_row(
            t.get("incident_id", ""),
            t.get("title", "")[:50],
            t.get("severity", ""),
            t.get("target_type", ""),
        )
    console.print(table)


# ---------------------------------------------------------------------------
# analyze
# ---------------------------------------------------------------------------
@main.command()
@click.argument("target_name")
@click.option("--type", "target_type", default="system",
              type=click.Choice(["http_endpoint", "tcp_port", "process", "system", "docker_container"]))
@click.pass_context
def analyze(ctx, target_name, target_type):
    """Run a diagnostic analysis on a target."""
    config = ctx.obj["config"]
    from .database import Database
    from .detector import Detector, Anomaly
    from .diagnoser import Diagnoser

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))

    async def _run():
        # Create a synthetic anomaly for analysis
        anomaly = Anomaly(
            name=f"{target_name}_analysis",
            anomaly_type="manual_analysis",
            severity="warning",
            description=f"Manual diagnostic analysis for {target_name}",
            target_name=target_name,
            target_type=target_type,
        )

        diagnoser = Diagnoser(config, db=db)
        console.print(f"[bold]Analyzing {target_name} ({target_type})...[/bold]")

        diagnosis = await diagnoser.diagnose(anomaly)
        if diagnosis:
            console.print(Panel(
                f"[bold]Root Cause:[/bold] {diagnosis.root_cause}\n"
                f"[bold]Confidence:[/bold] {diagnosis.confidence}\n\n"
                f"[bold]Contributing Factors:[/bold]\n"
                + "\n".join(f"  - {f}" for f in diagnosis.contributing_factors)
                + f"\n\n[bold]Recommended Actions:[/bold]\n"
                + "\n".join(f"  - {a.get('action', '')} on {a.get('target', '')}: {a.get('reason', '')}"
                           for a in diagnosis.recommended_actions)
                + f"\n\n[bold]Explanation:[/bold]\n{diagnosis.explanation}",
                title="Diagnosis",
            ))
            if diagnosis.token_usage:
                console.print(f"\n[dim]Tokens used: {diagnosis.token_usage}[/dim]")
        else:
            console.print("[yellow]No diagnosis available. Check LLM configuration.[/yellow]")

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# history
# ---------------------------------------------------------------------------
@main.group()
def history():
    """View metrics, actions, and token usage history."""
    pass


@history.command("tokens")
@click.pass_context
def history_tokens(ctx):
    """Show LLM token usage statistics."""
    config = ctx.obj["config"]
    from .database import Database

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    usage = db.get_token_usage()

    table = Table(title="LLM Token Usage")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right")

    table.add_row("Prompt Tokens", f"{usage['prompt_tokens']:,}")
    table.add_row("Completion Tokens", f"{usage['completion_tokens']:,}")
    table.add_row("Total Tokens", f"{usage['total_tokens']:,}")
    table.add_row("Estimated Cost", f"${usage['cost_usd']:.4f}")

    console.print(table)


@history.command("actions")
@click.option("--incident-id", "-i", help="Filter by incident ID")
@click.option("--limit", "-n", default=20, help="Max actions to show")
@click.pass_context
def history_actions(ctx, incident_id, limit):
    """Show action history."""
    config = ctx.obj["config"]
    from .database import Database

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    actions = db.get_actions(incident_id=incident_id, limit=limit)

    if not actions:
        console.print("[dim]No actions recorded[/dim]")
        return

    table = Table(title="Action History")
    table.add_column("Time")
    table.add_column("Action", style="cyan")
    table.add_column("Target")
    table.add_column("Incident")
    table.add_column("Success")
    table.add_column("Result")

    for a in actions:
        success = "[green]YES[/green]" if a.get("success") else "[red]NO[/red]"
        table.add_row(
            str(a.get("created_at", ""))[:19],
            a.get("action_type", ""),
            a.get("target", "")[:30],
            a.get("incident_id", "")[:15] if a.get("incident_id") else "",
            success,
            (a.get("result", "") or "")[:40],
        )

    console.print(table)


@history.command("metrics")
@click.argument("target_name")
@click.option("--metric", "-m", help="Metric name to filter")
@click.option("--limit", "-n", default=50, help="Max data points")
@click.pass_context
def history_metrics(ctx, target_name, metric, limit):
    """Show metric history for a target."""
    config = ctx.obj["config"]
    from .database import Database

    db = Database(config.get("database", {}).get("path", "data/incidents.db"))
    metrics = db.get_metrics(target_name, metric_name=metric, limit=limit)

    if not metrics:
        console.print(f"[dim]No metrics for {target_name}[/dim]")
        return

    table = Table(title=f"Metrics: {target_name}")
    table.add_column("Time")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right")

    for m in metrics:
        table.add_row(
            str(m.get("recorded_at", ""))[:19],
            m.get("metric_name", ""),
            f"{m.get('metric_value', 0):.2f}",
        )

    console.print(table)


if __name__ == "__main__":
    main()
