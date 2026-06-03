# DevOps Incident Agent

```
 ____              ____             _      ___                    _   
|  _ \  _____   __/ ___|  ___ _ __ | |_   |_ _|_ __  _ __  _   _| |_ 
| | | |/ _ \ \ / /\___ \ / _ \ '_ \| __|   | || '_ \| '_ \| | | | __|
| |_| |  __/\ V /  ___) |  __/ | | | |_    | || | | | | | | |_| | |_ 
|____/ \___| \_/  |____/ \___|_| |_|\__|  |___|_| |_|_| |_|\__,_|\__|
                                                                     
    Autonomous Infrastructure Monitoring, Incident Detection,
              Auto-Healing, and Runbook Generation
```

An autonomous DevOps agent that continuously monitors infrastructure, detects incidents through anomaly analysis, performs LLM-powered root cause diagnosis, executes pre-approved healing actions, and generates runbooks from resolved incidents.

## Features

- **Autonomous Monitoring** -- HTTP endpoints, TCP ports, processes, system resources, Docker containers
- **Anomaly Detection** -- Response time spikes, error rate increases, resource exhaustion, service unreachability
- **LLM-Powered Diagnosis** -- Root cause analysis using OpenAI-compatible APIs with full context gathering
- **Auto-Healing** -- Pre-approved action whitelist: restart services, clear cache, scale up, rollback, rotate logs
- **Incident Lifecycle** -- open -> investigating -> mitigating -> resolved -> post-mortem with full timeline
- **Runbook Generation** -- LLM generates reusable runbooks from resolved incidents
- **Multi-Channel Alerts** -- Slack, PagerDuty, email, generic webhooks with escalation rules
- **Dry-Run Mode** -- Diagnose and suggest without executing dangerous actions
- **Token Tracking** -- Full LLM token usage accounting
- **SQLite Storage** -- Incidents, actions, metrics, healing logs, token usage all persisted

## Architecture

```
                   +------------------+
                   |   CLI Interface  |
                   |  (cli.py)        |
                   +--------+---------+
                            |
                   +--------v---------+
                   |   Agent Loop     |
                   |  (agent.py)      |
                   |                  |
                   |  Monitor         |
                   |    |             |
                   |  Detect          |
                   |    |             |
                   |  Diagnose (LLM)  |
                   |    |             |
                   |  Heal            |
                   |    |             |
                   |  Report/Alert    |
                   +--------+---------+
                            |
         +--------+---------+---------+----------+
         |        |         |         |          |
    +----v--+ +---v---+ +--v----+ +--v-----+ +-v----------+
    |Monitor| |Detect | |Diagnos| |Healer  | |Incident Mgr|
    +-------+ +-------+ +-------+ +--------+ +------------+
         |        |         |         |          |
    +----v--------v---------v---------v----------v---------+
    |                    Database (SQLite)                 |
    |  incidents | actions | metrics | healing_logs | ...  |
    +------------------------------------------------------+
```

## Installation

```bash
# Clone the repository
cd devops-incident-agent

# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Or install as a package
pip install -e .
```

## Quick Start

```bash
# 1. Copy and edit configuration
cp config.example.yaml config.yaml
cp .env.example .env
# Edit config.yaml with your targets and thresholds
# Edit .env with your API keys

# 2. Run a single monitoring cycle
python -m src.cli monitor --once

# 3. Start the autonomous agent
python -m src.cli monitor

# 4. Start in dry-run mode (no actions executed)
python -m src.cli monitor --dry-run
```

## CLI Reference

### monitor

Start the autonomous monitoring agent.

```bash
# Run continuous monitoring
python -m src.cli monitor

# Run with custom interval (seconds)
python -m src.cli monitor --interval 60

# Run a single cycle
python -m src.cli monitor --once

# Dry-run mode
python -m src.cli monitor --dry-run
```

### heal

Execute a healing action on a target.

```bash
# Restart a service
python -m src.cli heal restart_service nginx

# Restart a Docker container
python -m src.cli heal restart_container web-app

# Clear Redis cache
python -m src.cli heal clear_cache redis -p cache_type=redis

# Dry-run (show what would happen)
python -m src.cli heal restart_service nginx --dry-run

# Scale up a deployment
python -m src.cli heal scale_up web-deployment -p replicas=3

# Rollback a Kubernetes deployment
python -m src.cli heal rollback_deployment web-deployment

# Rotate logs
python -m src.cli heal rotate_logs nginx
```

### incident

Manage incidents through their lifecycle.

```bash
# List all incidents
python -m src.cli incident list

# List only critical incidents
python -m src.cli incident list --severity critical

# List open incidents
python -m src.cli incident list --status open

# Show incident details with timeline
python -m src.cli incident show INC-A1B2C3D4

# Update incident status
python -m src.cli incident update INC-A1B2C3D4 --status resolved -m "Service recovered"

# Generate post-mortem
python -m src.cli incident post-mortem INC-A1B2C3D4

# Generate LLM-enhanced post-mortem
python -m src.cli incident post-mortem INC-A1B2C3D4 --llm
```

### runbook

Generate and manage runbooks from incidents.

```bash
# Generate a runbook from a resolved incident
python -m src.cli runbook generate INC-A1B2C3D4

# List available runbook templates
python -m src.cli runbook list
```

### analyze

Run diagnostic analysis on a target.

```bash
# Analyze a system
python -m src.cli analyze my-server --type system

# Analyze an HTTP endpoint
python -m src.cli analyze web-api --type http_endpoint

# Analyze a Docker container
python -m src.cli analyze web-app --type docker_container
```

### history

View metrics, actions, and token usage.

```bash
# Show LLM token usage
python -m src.cli history tokens

# Show recent actions
python -m src.cli history actions

# Show actions for a specific incident
python -m src.cli history actions --incident-id INC-A1B2C3D4

# Show metric history for a target
python -m src.cli history metrics web-api

# Show specific metric
python -m src.cli history metrics web-api -m response_time_ms
```

## Configuration

### config.yaml

```yaml
agent:
  interval: 30          # Seconds between monitoring cycles
  dry_run: false        # Set true to prevent action execution
  log_level: INFO

llm:
  enabled: true
  model: gpt-4
  max_tokens: 2048
  temperature: 0.2
  track_tokens: true

targets:
  http_endpoints:
    - name: "web-frontend"
      url: "https://example.com/health"
      expected_status: 200

  tcp_ports:
    - name: "database"
      host: "localhost"
      port: 5432

  processes:
    - name: "nginx"
      pattern: "nginx"

  docker_containers:
    - name: "web-app"
      container: "web-app"

thresholds:
  cpu_percent: 85.0
  memory_percent: 90.0
  disk_percent: 85.0
  response_time_ms: 5000

healing:
  allowed_actions:
    - restart_service
    - clear_cache
    - restart_container
  restart_service:
    cooldown_seconds: 300
    max_per_hour: 3

alerting:
  min_severity: warning
  slack:
    enabled: true
    channel: "#incidents"
```

### Environment Variables

Environment variables override config file values.

| Variable | Config Key | Description |
|----------|-----------|-------------|
| `OPENAI_API_KEY` | `llm.api_key` | OpenAI API key |
| `OPENAI_BASE_URL` | `llm.base_url` | OpenAI-compatible API base URL |
| `OPENAI_MODEL` | `llm.model` | Model name |
| `AGENT_INTERVAL` | `agent.interval` | Polling interval in seconds |
| `AGENT_DRY_RUN` | `agent.dry_run` | Enable dry-run mode |
| `SLACK_WEBHOOK_URL` | `alerting.slack.webhook_url` | Slack webhook URL |
| `PAGERDUTY_ROUTING_KEY` | `alerting.pagerduty.routing_key` | PagerDuty routing key |
| `SMTP_HOST` | `alerting.email.smtp_host` | SMTP server host |
| `PROMETHEUS_URL` | `collectors.prometheus.url` | Prometheus server URL |
| `GRAFANA_URL` | `collectors.grafana.url` | Grafana server URL |
| `DATABASE_PATH` | `database.path` | SQLite database file path |

## Severity Levels

| Level | Description | Auto-Heal | Alert |
|-------|-------------|-----------|-------|
| **critical** | Service down, data loss risk | Yes | Immediate |
| **warning** | Degraded performance, elevated errors | Yes | After 5 min |
| **info** | Anomaly detected, informational | Optional | After 15 min |

## Healing Actions

| Action | Description | Requirements |
|--------|-------------|--------------|
| `restart_service` | Restart a systemd service | systemd |
| `clear_cache` | Clear system or Redis cache | root / redis-cli |
| `scale_up` | Scale Kubernetes deployment or Docker Compose | kubectl / docker-compose |
| `rollback_deployment` | Rollback Kubernetes deployment | kubectl |
| `rotate_logs` | Force log rotation | logrotate |
| `restart_container` | Restart a Docker container | docker |
| `restart_pod` | Delete a Kubernetes pod (auto-recreated) | kubectl |
| `flush_dns` | Flush DNS resolver cache | systemd-resolved |
| `kill_process` | Kill a process by name or PID | kill/pkill |

All healing actions must be in the `healing.allowed_actions` whitelist. Rate limiting and cooldowns are configurable per action.

## Database Schema

SQLite database with the following tables:

- **incidents** -- Incident records with lifecycle status
- **incident_timeline** -- Chronological event log per incident
- **actions** -- Healing actions taken and their results
- **metrics** -- Time-series metric data points
- **healing_logs** -- Detailed healing action execution logs
- **token_usage** -- LLM API token consumption tracking

## Data Collection

The agent collects data from multiple sources:

- **Prometheus** -- Query metrics via PromQL
- **Grafana** -- Annotations and dashboard data
- **Docker API** -- Container stats and status
- **systemd journal** -- Service logs via journalctl
- **File logs** -- Tail log files for error patterns

## Development

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run with verbose logging
python -m src.cli -v monitor --once

# Run from source
PYTHONPATH=. python src/cli.py monitor --once
```

## Project Structure

```
devops-incident-agent/
  config.example.yaml     # Example configuration
  .env.example            # Example environment variables
  requirements.txt        # Python dependencies
  pyproject.toml          # Package configuration
  README.md               # This file
  src/
    __init__.py           # Package init
    cli.py                # CLI interface (click + rich)
    agent.py              # Main agent loop
    monitor.py            # Health check engine
    detector.py           # Anomaly detection
    diagnoser.py          # LLM-powered diagnosis
    healer.py             # Auto-healing actions
    incident_manager.py   # Incident lifecycle management
    runbook_generator.py  # LLM runbook generation
    alerter.py            # Multi-channel alerting
    collector.py          # Metrics and log collection
    database.py           # SQLite persistence layer
    config.py             # YAML + env config loader
```

## License

MIT License
