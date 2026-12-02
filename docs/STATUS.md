# Status

Updated 2026-12-01.

- **Stage:** phase 1 of [PLAN.md](PLAN.md) is done. Phase 0 has one criterion left: checking the dashboard with the Playwright MCP server.
- **Done:**
  - **Before phase 0:** the design docs and guidelines in `docs/`; the seed memory (12 runbooks and 13 past incidents) in `data/`; the judge's labeling set, labeled by a person, in `data/evals/judge-labels.yaml`.
  - **Phase 0:** the uv project, domain models, ports, contract suites, the scenario format with `bad-deploy-checkout`, the composition root, the dashboard scaffold and the checks. `npm run check` passes on a fresh clone. The GitHub Actions workflow hasn't run yet, since nothing is pushed.
  - **Phase 1:** SQLite stores, the two simulated sources, intake (deduplication, grouping, echoes, recovery), the lifecycle with escalation, the outbox, the inbox and the `incimesh` CLI. Escalation and updates to the sources run in the server's worker loop, so they need `npm run dev` running (#80).
- **Next:**
  - Check the dashboard with the Playwright MCP server, which `.mcp.json` configures. Claude Code offers to enable it when a session starts in the project.
  - Phase 2: investigation and the approval gate, with the scripted model.
- **Open decisions:** the Bedrock model (chosen by rule at the end of phase 3).

## HTTP API

| Endpoint | What it does | Status |
| :--- | :--- | :--- |
| `GET /api/health` | Reports the backend's status, profile and enabled sources | Built (phase 0) |
| Decision endpoint | Takes acknowledge, approve, escalate and mark resolved from the dashboard and Slack | Phase 2 |
| Dashboard API | Incidents, events, the inbox, settings, scenarios and eval results, polled every 1–2 seconds | Phase 4 |
| Source webhooks | Receive alerts on AWS. Locally, simulated sources call intake directly. | Phase 5 (intake webhook); phase 6 (CloudWatch through SNS, and the legacy monitor on AWS) |

## CLI

Run with `uv run incimesh`. Every command reads and writes `.incimesh/`, or `INCIMESH_DATA` if set.

| Command | What it does | Status |
| :--- | :--- | :--- |
| `incimesh fire SCENARIO [--no-wait]` | Fires a scenario's alerts through the simulated sources, waiting each alert's delay unless `--no-wait` | Built (phase 1) |
| `incimesh incidents` | Lists incidents, newest first | Built (phase 1) |
| `incimesh pages` | Lists pages, oldest first | Built (phase 1) |
| `incimesh show INCIDENT` | Shows an incident's owner, each source's alert with its last action result, and the timeline | Built (phase 1) |
| `incimesh ack`, `escalate` or `resolve INCIDENT [--as NAME]` | Acts on an incident as the named person | Built (phase 1) |
| `incimesh roster [NAME ...]` | Shows the roster, or replaces it in escalation order | Built (phase 1) |
| `uv run evals/labeling.py` | Opens the judge labeling page | Built |

## MCP servers and tools

The agent reaches telemetry and actions only through MCP tools, namespaced by source (for example `alertmanager.query_metrics`). It sees read-only tools only.

| Server | Tools | Kind | Status |
| :--- | :--- | :--- | :--- |
| Metrics | `query_metrics` | Read-only | Phase 2 (local, from scenario fixtures); phase 6 (AWS, through AgentCore Gateway) |
| Logs | `query_logs` | Read-only | Phase 2; phase 6 |
| Deploys | `list_recent_deploys` | Read-only | Phase 2; phase 6 |
| Actions | `rollback_deploy`, `toggle_feature_flag`, `set_concurrency` | Mutating: only the `execute` node calls them, after an approval | Phase 2; phase 6 |
| Not MCP: memory | `search_runbooks`, `search_incidents`, through the `Retriever` port | Read-only | Phase 2 |
| Not MCP: lifecycle | `close_incident`, called by the incident lifecycle | Mutating | Phase 2 |
| Playwright (development only, in `.mcp.json`) | Browser navigation and page snapshots, for checking dashboard pages | Not part of the product | Configured, not yet used |
