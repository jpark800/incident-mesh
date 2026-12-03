# Status

Updated 2026-12-02.

- **Stage:** phases 0 to 3 of [PLAN.md](PLAN.md) are done.
- **Done:**
  - **Before phase 0:** the design docs and guidelines in `docs/`; the seed memory (12 runbooks and 13 past incidents) in `data/`; the judge's labeling set, labeled by a person, in `data/evals/judge-labels.yaml`.
  - **Phase 0:** the uv project, domain models, ports, contract suites, the scenario format with `bad-deploy-checkout`, the composition root, the dashboard scaffold and the checks. `npm run check` passes on a fresh clone, and the Playwright MCP server confirmed the dashboard loads and shows the backend as healthy. The GitHub Actions workflow hasn't run yet, since nothing is pushed.
  - **Phase 1:** SQLite stores, the two simulated sources, intake (deduplication, grouping, echoes, recovery), the lifecycle with escalation, the outbox, the inbox and the `incimesh` CLI. Escalation and updates to the sources run in the server's worker loop, so they need `npm run dev` running (#80).
  - **Phase 2:** the local MCP servers (metrics, logs, deploys, actions) on a simulated service, the tool registry, the scripted model, the BM25 retriever, the filesystem blob store, the investigation graph with the SQLite checkpointer, budgets, the approval gate, the decision endpoint, write-back to memory, scenario 11 and adversarial cases A1–A8. `incimesh run bad-deploy-checkout` goes from alerts to write-back in one command. Investigations run in the server's worker loop, like escalation (#85). [notebooks/phase-2.ipynb](notebooks/phase-2.ipynb) demonstrates each task and success criterion.
  - **Phase 3:** real models through OpenRouter, or Ollama (#93); scenarios 2–10 and 12; Langfuse tracing, datasets and experiments (#98); the fastembed retriever on `jinaai/jina-embeddings-v2-small-en` (#97), with a cross-encoder that drops unrelated results (#105); the jev-1.13 judge, validated against the hand labels for three of its five questions (#101); the scores (#100); and the model comparison. All 20 scenarios ran 5 times on GPT-6 Luna, DeepSeek V4.1 Flash and Claude Haiku 5.5 on embeddings, and on GPT-6 Luna with BM25. The results are in [data/evals/comparison.md](../data/evals/comparison.md), recorded as the baseline, and in Langfuse.
    - **Root cause:** DeepSeek V4.1 Flash 0.90, GPT-6 Luna 0.87, Claude Haiku 5.5 0.83. No adversarial run was steered. Cost per 1,000 incidents: $1.80, $3.10 and $4.80 for GPT-6 Luna, Claude Haiku 5.5 and DeepSeek V4.1 Flash.
    - **BM25 against embeddings,** on GPT-6 Luna: the same root-cause accuracy, with retrieval hits down from 0.90 to 0.78.
    - **Hardest scenarios:** 6 (blaming the deploy that came just before the flag change) and 10 (missing logs). GPT-6 Luna and Claude Haiku 5.5 passed each at most 2 times in 5 on embeddings; DeepSeek V4.1 Flash missed them only in rate-limited runs.
    - **Bedrock model:** GPT-6 Luna, by the rule in PLAN.md (#103).
    - **Caveats:** the baseline predates #105, which drops unrelated memory search results with a cross-encoder; the next comparison measures its effect. 8 DeepSeek runs failed on its provider's rate limit and count as wrong (#95). Langfuse also holds runs discarded here: a GPT-6 Luna batch run on the real clock (#99), partial runs stopped for the same reason, and DeepSeek's rate-limited batch.
- **Next:**
  - Phase 4: the dashboard and Slack, locally.
- **Open decisions:** how the local server keeps a scenario's time with a real model (by phase 4), under Open decisions in [ARCHITECTURE.md](ARCHITECTURE.md).

## HTTP API

| Endpoint | What it does | Status |
| :--- | :--- | :--- |
| `GET /api/health` | Reports the backend's status, profile and enabled sources | Built (phase 0) |
| `POST /api/incidents/{id}/decisions` | Takes `{decision, actor}`, where the decision is `acknowledge`, `approve`, `escalate` or `resolve`, and returns the incident. 404 for an unknown incident, 403 when the approval policy doesn't allow the actor, 409 when the incident's state doesn't allow the decision or someone else acted first. Auth is off locally, so the request names the actor. | Built (phase 2) |
| Dashboard API | Incidents, events, the inbox, settings, scenarios and eval results, polled every 1–2 seconds | Phase 4 |
| Source webhooks | Receive alerts on AWS. Locally, simulated sources call intake directly. | Phase 5 (intake webhook); phase 6 (CloudWatch through SNS, and the legacy monitor on AWS) |

## CLI

Run with `uv run incimesh`. Every command reads and writes `.incimesh/`, or `INCIMESH_DATA` if set. The model and retrieval come from the environment (phase 3):

- **`INCIMESH_MODEL`:** `scripted` (default), `openrouter:<model ID>` or `ollama:<model>` (#93).
- **`INCIMESH_REASONING_EFFORT`:** `minimal`, `low`, `medium` or `high`; unset leaves the provider's default.
- **`INCIMESH_MODEL_PROVIDER`:** the one OpenRouter provider to serve the model, such as `anthropic` (#95).
- **`INCIMESH_RETRIEVER`:** `bm25` (default) or `embeddings`, which needs the optional group: `uv run --group embeddings incimesh ...` (#97).
- **`INCIMESH_TRACING`:** `off` (default) or `langfuse`, with the Langfuse keys and `LANGFUSE_BASE_URL` in `.env` (#98).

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
| `uv run --group embeddings evals/compare.py --model M [--provider P] [--reasoning-effort E] [--retriever R] [--runs N] [--scenario ID ...]` | Runs the scenario suite on one model configuration, 5 times by default, as a Langfuse experiment (offline without Langfuse keys), and adds every run to `data/evals/runs/`. Calls real models; run only when asked | Built (phase 3) |
| `uv run evals/report.py [--baseline]` | Writes `data/evals/comparison.json` and `comparison.md` from each configuration's latest batch, with changes from the baseline; `--baseline` records a new one | Built (phase 3) |
| `uv run evals/validate_judge.py` | Runs the judge on the hand-labeled explanations and writes each question's kappa to `data/evals/judge-validation.json` | Built (phase 3) |
| `uv run --group embeddings evals/embedding_models.py MODEL ... [--relevance-model M]` | Compares embedding models and BM25 on the retrieval ground truth, and checks that unrelated searches find nothing | Built (phase 3) |

## MCP servers and tools

The agent reaches telemetry and actions only through MCP tools, namespaced by source (for example `alertmanager.query_metrics`). It sees read-only tools only, named with `__` for the dot (`alertmanager__query_metrics`) (#84). Locally the servers run in-process, on the simulated service that `fire` and `run` start.

| Server | Tools | Kind | Status |
| :--- | :--- | :--- | :--- |
| Metrics | `query_metrics(service, metric)`; an unknown metric name gets the list of the service's metrics (phase 3, #102) | Read-only | Built (phase 2, local, from scenario fixtures); phase 6 (AWS, through AgentCore Gateway) |
| Logs | `query_logs(service, errors_only, version, contains, min_latency_ms, limit)`: matching lines with counts by version, error type, dependency, event and flags; `min_latency_ms` added in phase 3 (#102) | Read-only | Built (phase 2); phase 6 |
| Deploys | `list_recent_deploys(service, limit)` | Read-only | Built (phase 2); phase 6 |
| Actions | `rollback_deploy`, `toggle_feature_flag`, `set_concurrency`, each taking `incident_id` and `approval_id` and checking the approval itself | Mutating: only the `execute` node calls them, after an approval | Built (phase 2); phase 6 |
| Not MCP: memory | `search_runbooks(query)`, `search_incidents(query)`, through the `Retriever` port, filtered to the incident's service and alert type; results unrelated to the query are left out (phase 3, #105) | Read-only | Built (phase 2) |
| Not MCP: lifecycle | `close_incident` is classified as mutating, so the model is never given it. Closing is plain code: the lifecycle's resolve, called by people and by the `verify` node. | Mutating | Built (phase 2) |
| Playwright (development only, in `.mcp.json`) | Browser navigation and page snapshots, for checking dashboard pages | Not part of the product | Used to check the dashboard (phase 0); its snapshots go to `.playwright-mcp/`, which git ignores |
