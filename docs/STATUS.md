# Status

Updated 2026-12-02.

- **Stage:** phase 2 of [PLAN.md](PLAN.md) is done. Phase 0 has one criterion left: checking the dashboard with the Playwright MCP server.
- **Done:**
  - **Before phase 0:** the design docs and guidelines in `docs/`; the seed memory (12 runbooks and 13 past incidents) in `data/`; the judge's labeling set, labeled by a person, in `data/evals/judge-labels.yaml`.
  - **Phase 0:** the uv project, domain models, ports, contract suites, the scenario format with `bad-deploy-checkout`, the composition root, the dashboard scaffold and the checks. `npm run check` passes on a fresh clone. The GitHub Actions workflow hasn't run yet, since nothing is pushed.
  - **Phase 1:** SQLite stores, the two simulated sources, intake (deduplication, grouping, echoes, recovery), the lifecycle with escalation, the outbox, the inbox and the `incimesh` CLI. Escalation and updates to the sources run in the server's worker loop, so they need `npm run dev` running (#80).
  - **Phase 2:** the local MCP servers (metrics, logs, deploys, actions) on a simulated service, the tool registry, the scripted model, the BM25 retriever, the filesystem blob store, the investigation graph with the SQLite checkpointer, budgets, the approval gate, the decision endpoint, write-back to memory, scenario 11 and adversarial cases A1–A8. `incimesh run bad-deploy-checkout` goes from alerts to write-back in one command. Investigations run in the server's worker loop, like escalation (#85). [notebooks/phase-2.ipynb](notebooks/phase-2.ipynb) demonstrates each task and success criterion.
- **Next:**
  - Check the dashboard with the Playwright MCP server, which `.mcp.json` configures. Claude Code offers to enable it when a session starts in the project.
  - Phase 3: real models through OpenRouter, Langfuse tracing, local embeddings with fastembed (#92), the eval suite and the explanation judge.
- **Open decisions:** the Bedrock model (chosen by rule at the end of phase 3); the embedding model fastembed runs (phase 3).

## HTTP API

| Endpoint | What it does | Status |
| :--- | :--- | :--- |
| `GET /api/health` | Reports the backend's status, profile and enabled sources | Built (phase 0) |
| `POST /api/incidents/{id}/decisions` | Takes `{decision, actor}`, where the decision is `acknowledge`, `approve`, `escalate` or `resolve`, and returns the incident. 404 for an unknown incident, 403 when the approval policy doesn't allow the actor, 409 when the incident's state doesn't allow the decision or someone else acted first. Auth is off locally, so the request names the actor. | Built (phase 2) |
| Dashboard API | Incidents, events, the inbox, settings, scenarios and eval results, polled every 1–2 seconds | Phase 4 |
| Source webhooks | Receive alerts on AWS. Locally, simulated sources call intake directly. | Phase 5 (intake webhook); phase 6 (CloudWatch through SNS, and the legacy monitor on AWS) |

## CLI

Run with `uv run incimesh`. Every command reads and writes `.incimesh/`, or `INCIMESH_DATA` if set.

| Command | What it does | Status |
| :--- | :--- | :--- |
| `incimesh run SCENARIO [--as NAME]` | Fires a scenario's alerts, runs the investigation in-process, approves the proposed action as the named person (default: first on the roster), and shows the incident once it is written back | Built (phase 2) |
| `incimesh fire SCENARIO [--no-wait]` | Starts the simulated service on the scenario, adds its memory fixtures, and fires its alerts through the simulated sources, waiting each alert's delay unless `--no-wait`. The server investigates. | Built (phase 1); scenario state and memory fixtures (phase 2) |
| `incimesh incidents` | Lists incidents, newest first | Built (phase 1) |
| `incimesh pages` | Lists pages, oldest first | Built (phase 1) |
| `incimesh show INCIDENT` | Shows an incident's owner, investigation status, proposed action, each source's alert with its last action result, and the timeline | Built (phase 1); investigation (phase 2) |
| `incimesh approve INCIDENT [--as NAME]` | Approves the proposed action as the named person; the server runs it | Built (phase 2) |
| `incimesh ack`, `escalate` or `resolve INCIDENT [--as NAME]` | Acts on an incident as the named person | Built (phase 1) |
| `incimesh roster [NAME ...]` | Shows the roster, or replaces it in escalation order | Built (phase 1) |
| `uv run evals/labeling.py` | Opens the judge labeling page | Built |

## MCP servers and tools

The agent reaches telemetry and actions only through MCP tools, namespaced by source (for example `alertmanager.query_metrics`). It sees read-only tools only, named with `__` for the dot (`alertmanager__query_metrics`) (#84). Locally the servers run in-process, on the simulated service that `fire` and `run` start.

| Server | Tools | Kind | Status |
| :--- | :--- | :--- | :--- |
| Metrics | `query_metrics(service, metric)` | Read-only | Built (phase 2, local, from scenario fixtures); phase 6 (AWS, through AgentCore Gateway) |
| Logs | `query_logs(service, errors_only, version, contains, limit)`: matching lines with counts by version, error type, dependency, event and flags | Read-only | Built (phase 2); phase 6 |
| Deploys | `list_recent_deploys(service, limit)` | Read-only | Built (phase 2); phase 6 |
| Actions | `rollback_deploy`, `toggle_feature_flag`, `set_concurrency`, each taking `incident_id` and `approval_id` and checking the approval itself | Mutating: only the `execute` node calls them, after an approval | Built (phase 2); phase 6 |
| Not MCP: memory | `search_runbooks(query)`, `search_incidents(query)`, through the `Retriever` port, filtered to the incident's service and alert type | Read-only | Built (phase 2) |
| Not MCP: lifecycle | `close_incident` is classified as mutating, so the model is never given it. Closing is plain code: the lifecycle's resolve, called by people and by the `verify` node. | Mutating | Built (phase 2) |
| Playwright (development only, in `.mcp.json`) | Browser navigation and page snapshots, for checking dashboard pages | Not part of the product | Configured, not yet used |
