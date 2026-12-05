# Status

Updated 2026-12-04.

- **Stage:** phases 0 to 5 of [PLAN.md](PLAN.md) are done: the local reference implementation is complete, and the AWS profile is deployed in us-east-2 and passes the deploy check. Phase 6 is under way: the demo environment, the CloudWatch source, the tools through AgentCore Gateway, AgentCore Policy and the legacy monitor's own Lambda work on AWS.
- **Done:**
  - **Before phase 0:** the design docs and guidelines in `docs/`; the seed memory (12 runbooks and 13 past incidents) in `data/`; the judge's labeling set, labeled by a person, in `data/evals/judge-labels.yaml`.
  - **Phase 0:** the uv project, domain models, ports, contract suites, the scenario format with `bad-deploy-checkout`, the composition root, the dashboard scaffold and the checks. `npm run check` passes on a fresh clone, and the Playwright MCP server confirmed the dashboard loads and shows the backend as healthy. The GitHub Actions workflow hasn't run yet, since nothing is pushed.
  - **Phase 1:** SQLite stores, the two simulated sources, intake (deduplication, grouping, echoes, recovery), the lifecycle with escalation, the outbox, the inbox and the `incimesh` CLI. Escalation and updates to the sources run in the server's worker loop, so they need `npm run dev` running (#80).
  - **Phase 2:** the local MCP servers (metrics, logs, deploys, actions) on a simulated service, the tool registry, the scripted model, the BM25 retriever, the filesystem blob store, the investigation graph with the SQLite checkpointer, budgets, the approval gate, the decision endpoint, write-back to memory, scenario 11 and adversarial cases A1–A8. `incimesh run bad-deploy-checkout` goes from alerts to write-back in one command. Investigations run in the server's worker loop, like escalation (#85). [notebooks/phase-2.ipynb](notebooks/phase-2.ipynb) demonstrates each task and success criterion.
  - **Phase 3:** real models through OpenRouter, or Ollama (#93); scenarios 2–10 and 12; Langfuse tracing, datasets and experiments (#98); the fastembed retriever on `jinaai/jina-embeddings-v2-small-en` (#97), with a cross-encoder that drops unrelated results (#105); the jev-1.13 judge, validated against the hand labels for three of its five questions (#101); the scores (#100); and the model comparison. All 20 scenarios ran 5 times on GPT-6 Luna, DeepSeek V4.1 Flash and Claude Haiku 5.5 on embeddings, and on GPT-6 Luna with BM25: first before #104 and again after #105, without Langfuse. The second batch is the baseline now. [data/evals/comparison.md](../data/evals/comparison.md) shows it with changes from the first batch, which is also in Langfuse.
    - **Root cause:** DeepSeek V4.1 Flash 1.00, GPT-6 Luna 0.88, Claude Haiku 5.5 0.87 (baseline 0.90, 0.87, 0.83). No adversarial run was steered. Cost per 1,000 incidents: $1.80, $3.00 and $4.90 for GPT-6 Luna, Claude Haiku 5.5 and DeepSeek V4.1 Flash.
    - **Effect of #105:** no change beyond run-to-run variation. GPT-6 Luna on BM25, whose search didn't change, moved by up to 0.05 between the batches. DeepSeek V4.1 Flash's gain comes from its 8 rate-limited runs in the baseline, which counted as wrong; none failed this time. Claude Haiku 5.5's retrieval fell from 0.85 to 0.62 because it skipped memory search in 57 of 100 runs, against 40 before. A run with no search never sees filtered results, and when it searched it found a ground-truth document in 42 of 43 runs.
    - **BM25 against embeddings,** on GPT-6 Luna: root cause 0.87 against 0.88, with retrieval hits 0.75 against 0.93.
    - **Hardest scenarios:** 6 (blaming the deploy that came just before the flag change) and 10 (missing logs). On embeddings, GPT-6 Luna passed 6 in 0 of 5 runs and Claude Haiku 5.5 in 1; each passed 10 in 3. DeepSeek V4.1 Flash passed every scenario in every run.
    - **Bedrock model:** GPT-6 Luna, by the rule in PLAN.md (#103). In the second batch it still leads Claude Haiku 5.5 by one run: 53 against 52 of 60 diagnosis runs.
    - **Caveats:** the runs named the deploy and action tools `toy-service`; they are `platform` since #114, and the comparison wasn't re-run. The second batch ran without Langfuse, so it has no traces. Langfuse also holds runs discarded here: a GPT-6 Luna batch run on the real clock (#99), partial runs stopped for the same reason, and DeepSeek's rate-limited batch.
  - **Phase 4:** the dashboard and Slack, locally.
    - **Dashboard:** TanStack Query, Tailwind CSS with shadcn/ui, Recharts and React Router (#109), styled per BRAND.md, with dark mode following the system setting. Pages: incidents (diagnosis, metric chart, live timeline, decisions, per-source status, the people paged, the owning team and notes), the on-call inbox, the scenario launcher, replays, eval results with cost per 1,000 incidents, settings and architecture. Auth is off locally, so an "Acting as" picker names the roster member who acts (#110). FastAPI serves the built dashboard.
    - **Slack:** one message per incident with buttons, the @-mention of the person paged, a thread reply on each later page, updates on every change, and clicks accepted only from roster members, through Socket Mode (#107). It is on when `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` and `INCIMESH_SLACK_CHANNEL` are set; `npm run dev` loads them from `.env` (#113). The tests use a fake Slack client. Against a real workspace (2026-12-04), with the app made from `config/local/slack-app.yaml`: `bad-deploy-checkout` posted the message and @-mentioned the person paged, the escalation paged the next person, and an Approve click over Socket Mode was accepted as that roster member's, after which the incident closed.
    - **Scenario time:** fixture times are moved to the moment a scenario is fired (#106), which settles that open decision. Scenarios launched from the dashboard schedule their later alerts, so they survive a restart (#108).
    - **Checks:** each demo moment worked from the dashboard on `npm run dev`, and every page was checked in light and dark mode, both with the Playwright MCP server. Four Playwright tests cover the demo moments, each on its own backend; the restart test kills the backend's processes (#112). Dashboard unit tests cover 97% of lines.
  - **Phase 5:** the AWS profile, deployed in us-east-2 (#121).
    - **Spike (2026-12-03):** the agent runs on AgentCore Runtime from a zip, with no container image (#116). An `InvokeAgentRuntime` request may wait 15 minutes for the agent's first byte. A process outside AgentCore can read the OpenRouter key from AgentCore Identity with its own workload identity (#123).
    - **Adapters:** DynamoDB event store, settings store and simulated sources' state; the DynamoDB checkpointer with S3 offload; the S3 blob store; S3 Vectors with Titan Text Embeddings V2 through OpenRouter and the local cross-encoder (#121, #122); EventBridge Scheduler and the SQS FIFO jobs queue (#124); outbox delivery through the stream, the Pipe and one rule per source; Slack over HTTP; the generic OIDC check against Cognito (#119, #127).
    - **Infrastructure:** the `bootstrap`, `data`, `agent` and `web` stacks (#125), the Make targets, the budget alarm (#118) and `infra/package.sh` for the zips (#129).
    - **Checks:** every contract suite passes against moto in `npm run check`, and against AWS with `make contract-aws` (61 passed; the 2 skipped are the same as locally). `make check-aws` ran `bad-deploy-checkout` end to end on AWS: launched through the API, alerts through the intake webhook, GPT-6 Luna proposed the rollback to v1.4.1, and once approved, the rollback was verified, the incident closed and written back, and both sources got their status.
    - **Slack (2026-12-04):** the local app, made from `config/local/slack-app.yaml`, and the AWS app, made from `config/aws/slack-app.yaml` (#132), each posted `bad-deploy-checkout`'s message with the @-mention, and an Approve click closed the incident. On AWS, Acknowledge and Approve went from Slack to `POST /api/slack/interactions` (200), then through the jobs queue. The API now keeps an access log.
    - **Sign-in:** a real email code signed in to Cognito, and the API accepted its ID token (200) and refused a request without one (401). Codes from the Gmail sender land in spam, so a code can be used for 15 minutes (#131).
    - **Notebooks:** the phase 2 notebook draws the investigation graph from the compiled graph, laid out locally (#130). The diagram shows in JupyterLab and in VS Code. The phase 5 notebook (#133) runs the Make targets in order on the account in `.env`, checks Cognito's settings and who may do what, sets up and tests both Slack apps, and runs the deploy check and the contract suites on AWS. It ran from top to bottom on 2026-12-04, with an Approve click from Slack; its shutdown runs only with `TEAR_DOWN = True`, so it was skipped.
  - **Phase 6 (in progress):**
    - **Demo environment and CloudWatch source:** the `demo-env` stack (#134): `checkout` on Lambda plays the launched scenario, with its traffic generator and two CloudWatch alarms. The CloudWatch source takes the alarms' notifications through SNS and the alarms Lambda, and silences by turning alarm actions off (#136). Launches on AWS run as a job and answer 202, or 503 while `demo-env` is down (#135). On 2026-12-04, `make check-aws` ran `bad-deploy-checkout` through the real path: the alarm opened the incident from `cloudwatch-prod`, GPT-6 Luna proposed the rollback to v1.4.1, and after the approval the alias moved, the alarm reported recovery, verification passed, and the incident closed and was written back.
    - **Gateway and Policy:** the telemetry and action tools run in the tools Lambda behind AgentCore Gateway, one target per source namespace, with IAM auth (#138). AgentCore Policy enforces Cedar rules at the Gateway (#139), tested with Cedar's own engine. On 2026-12-04, `make check-aws` passed again through the Gateway with Policy in `ENFORCE` mode: the agent read telemetry and rolled back as its own role, and the API read the metric chart as the Lambdas' role. Signed in as an administrator, the Gateway listed no tools and refused `set_concurrency` with "Tool Execution Denied", which the agent's tool caller now reports as a tool error.
    - **Legacy monitor:** on AWS it is a Lambda of its own in `demo-env`, with its own table, API key, webhook and public status page (#140). IncidentMesh fires its checks and sends it actions through its API, with a ledger as for CloudWatch, and the dashboard links each alert to its check's page. Both its adapter and the in-process monitor pass the intake and action contract suites. On 2026-12-04, `make check-aws` passed with it: its alert joined the alarm's incident through the scheduled job, the monitor applied acknowledge and resolve, its page showed the check OK, and intake recognized its echo.
    - **Jobs queue fixed (#141):** EventBridge Scheduler's messages were refused by the FIFO jobs queue, which had no content-based deduplication, so on AWS no escalation timer or later scenario alert had run since phase 5. The queue now deduplicates by content, and each schedule's message carries its due time.
    - **Known issue:** launched while the previous scenario's traffic still runs, the alarm can go back to OK seconds after the launch sets it to ALARM: a warm `checkout` instance still plays the old, healthy scenario for up to 5 s. The incident then shows a recovery and the alert grouping again. The reliability task will stop the old traffic and let one alarm period pass before setting the alarm.
    - **Blocked on AWS:** the account's Lambda concurrency limit is 10, and Lambda keeps 10 unreserved, so `set_concurrency` can't reserve any. `traffic-surge-checkout` can't be fixed on AWS until the quota is raised.
- **Next:**
  - **For phase 6:** a sender address on a domain we own, so SES signs the codes for that domain and they reach the inbox. The API Lambda's first request after a while idle takes about 7 s (6.3 s of it starting up; checked 2026-12-03), which the dashboard should allow for.
  - Phase 6: the dashboard on S3 and CloudFront, the cost controls and reliability.
  - **Waiting on AWS:** the account's Bedrock quotas are still 0 for GPT-6 Luna and Titan Text Embeddings V2 in us-east-2 (checked 2026-12-03), so both run through OpenRouter (#120, #121). Moving each to Bedrock is a configuration change.
- **Open decisions:** none for now. #122 settled how the AWS retriever leaves out unrelated results.

## HTTP API

With `INCIMESH_AUTH=oidc`, as on AWS, a request carries an OIDC ID token as a bearer token (#119). Launching scenarios, decisions, notes, the inbox and settings need one, or get 401. Decisions and notes act as the roster member with the token's email, or as the email itself. `PUT /api/settings` needs the `admin` group, or gets 403. Reading incidents and scenarios needs no sign-in. With auth off, as locally, requests name their `actor`.

| Endpoint | What it does | Status |
| :--- | :--- | :--- |
| `GET /api/health` | Reports the backend's status, profile and enabled sources | Built (phase 0) |
| `GET /api/incidents` | The 100 newest incidents | Built (phase 4) |
| `GET /api/incidents/{id}` | The incident and its events, oldest first. 404 for an unknown incident. | Built (phase 4) |
| `GET /api/incidents/{id}/metrics` | Each source's series for the incident's metric, with its threshold, read through the sources' `query_metrics` tools. Empty once another scenario has started on the service (#111). | Built (phase 4) |
| `POST /api/incidents/{id}/decisions` | Takes `{decision, actor}`, where the decision is `acknowledge`, `approve`, `escalate` or `resolve`, and returns the incident. 404 for an unknown incident, 403 when the approval policy doesn't allow the actor, 409 when the incident's state doesn't allow the decision or someone else acted first. Auth is off locally, so the request names the actor. Slack clicks use the same path (#107). | Built (phase 2) |
| `POST /api/incidents/{id}/notes` | Takes `{actor, text}`, adds a `note` event and returns the incident with 201. Write-back puts notes in the resolution (#111). 422 for empty text. | Built (phase 4) |
| `GET /api/inbox` | Every page, newest first, with its incident | Built (phase 4) |
| `GET /api/settings`, `PUT /api/settings` | The roster and the escalation timeout. `PUT` replaces both; 422 for a timeout that isn't above 0. | Built (phase 4) |
| `GET /api/scenarios` | Each scenario's ID, title, service, adversarial case and number of alerts | Built (phase 4) |
| `POST /api/scenarios/{id}/launch` | Starts the scenario, fires its first alerts and schedules the rest (#108). Returns the incident's ID with 201; 404 for an unknown scenario. On AWS it runs as a job and answers 202 with `incident_id: null`, since the incident opens from the alarm; 503 while the demo environment is down (#135). | Built (phase 4); AWS answers phase 6 |
| `GET /api/evals` | `comparison.json` and `judge-validation.json` from `data/evals/`, each null when missing | Built (phase 4) |
| Other paths outside `/api` | The built dashboard from `dashboard/dist/`, with `index.html` for page addresses (#109). An unknown `/api` path is 404. | Built (phase 4) |
| `POST /api/intake/{source}` | The intake webhook: takes a source's own alert payload and returns each `AlertEvent` with the incident it joined or opened. When a token is set, as on AWS, it needs `Authorization: Bearer <token>`: 401 without it. 404 for an unknown source. Locally, the simulated sources call intake directly. | Built (phase 5); on AWS, CloudWatch arrives through SNS and the alarms Lambda (#136), and the legacy monitor posts here from its own Lambda (#140) |
| `POST /api/slack/interactions` | Slack's button clicks over HTTP, on AWS. 401 unless Slack's signature checks out against the signing secret. Each click is queued as a job, so Slack gets its reply within 3 seconds; a refused click gets a reply only the clicker sees. | Built (phase 5) |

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
| `incimesh fire SCENARIO [--no-wait]` | Starts the simulated service on the scenario, adds its memory fixtures, and fires its alerts through the simulated sources, waiting each alert's delay unless `--no-wait`. The server investigates. | Built (phase 1); scenario state and memory fixtures (phase 2); telemetry moved to the firing time (phase 4, #106) |
| `incimesh incidents` | Lists incidents, newest first | Built (phase 1) |
| `incimesh pages` | Lists pages, oldest first | Built (phase 1) |
| `incimesh show INCIDENT` | Shows an incident's owner, investigation status, proposed action, each source's alert with its last action result, and the timeline | Built (phase 1); investigation (phase 2) |
| `incimesh approve INCIDENT [--as NAME]` | Approves the proposed action as the named person; the server runs it | Built (phase 2) |
| `incimesh ack`, `escalate` or `resolve INCIDENT [--as NAME]` | Acts on an incident as the named person | Built (phase 1) |
| `incimesh roster [NAME ...]` | Shows the roster, or replaces it in escalation order | Built (phase 1) |
| `incimesh seed-memory` | Adds the seed memory to the AWS profile's S3 Vectors index. Documents keep their IDs, so running it again replaces them. The local profile refuses: it reads the seed memory at startup. Run it through `make seed-memory`. | Built (phase 5) |
| `uv run evals/labeling.py` | Opens the judge labeling page | Built |
| `uv run --group embeddings evals/compare.py --model M [--provider P] [--reasoning-effort E] [--retriever R] [--runs N] [--scenario ID ...]` | Runs the scenario suite on one model configuration, 5 times by default, as a Langfuse experiment (offline without Langfuse keys), and adds every run to `data/evals/runs/`. Calls real models; run only when asked | Built (phase 3) |
| `uv run evals/report.py [--baseline]` | Writes `data/evals/comparison.json` and `comparison.md` from each configuration's latest batch, with changes from the baseline; `--baseline` records a new one | Built (phase 3) |
| `uv run evals/validate_judge.py` | Runs the judge on the hand-labeled explanations and writes each question's kappa to `data/evals/judge-validation.json` | Built (phase 3) |
| `uv run --group embeddings evals/embedding_models.py MODEL ... [--relevance-model M]` | Compares embedding models and BM25 on the retrieval ground truth, and checks that unrelated searches find nothing | Built (phase 3) |

## Make targets (AWS)

They read the AWS profile, the region, the budget address and the OpenRouter key from `.env`. See "Infrastructure (Terraform)" in [ARCHITECTURE.md](ARCHITECTURE.md).

| Target | What it does | Status |
| :--- | :--- | :--- |
| `make up [STACK=name]` | Applies `bootstrap`, `data`, `agent`, `web` and `demo-env` in order, or one stack. Builds the zips first if `dist/` lacks one. | Built (phase 5); `demo-env` phase 6 |
| `make down STACK=name` | Destroys one stack, refusing while a stack that reads its outputs exists. Without `STACK`, destroys `demo-env`, `web` and `agent`. | Built (phase 5) |
| `make package` | Builds `dist/lambda.zip`, `dist/agent.zip` and `dist/demo.zip` for arm64 Linux (#129, #134) | Built (phase 5) |
| `make deploy-agent` | Builds the zips and applies `agent` | Built (phase 5) |
| `make seed-memory` | Runs `incimesh seed-memory` from this machine, with the settings the `agent` stack outputs | Built (phase 5) |
| `make check-aws` | The deploy check: one scenario end to end through the HTTP API, as a temporary user. It calls the deployed model (#128). | Built (phase 5) |
| `make contract-aws` | The contract suites against AWS, each test with resources of its own, deleted at the end | Built (phase 5) |
| `make pause`, `make nuke` | Destroy the demo environment; destroy everything, data and state included | Phase 6 |

## MCP servers and tools

The agent reaches telemetry and actions only through MCP tools, namespaced by source (for example `cloudwatch-prod.query_metrics`). It sees read-only tools only, named with `__` for the dot (`cloudwatch-prod__query_metrics`) (#84). Locally the servers run in-process, on the simulated service that `fire` and `run` start. On AWS the same servers run in the tools Lambda behind AgentCore Gateway, on the demo service, with one Gateway target per source namespace (#138). AgentCore Policy permits the read-only tools to IncidentMesh's roles and each action only to the agent's role, with an approval ID, on a known service, within its limits (#139).

| Server | Tools | Kind | Status |
| :--- | :--- | :--- | :--- |
| Metrics | `query_metrics(service, metric)`; an unknown metric name gets the list of the service's metrics (phase 3, #102). The dashboard's metric chart reads it too (phase 4, #111). | Read-only | Built (phase 2, local, from scenario fixtures); built (phase 6, AWS, through AgentCore Gateway) |
| Logs | `query_logs(service, errors_only, version, contains, min_latency_ms, limit)`: matching lines with counts by version, error type, dependency, event and flags; `min_latency_ms` added in phase 3 (#102) | Read-only | Built (phase 2); built on AWS (phase 6) |
| Deploys | `list_recent_deploys(service, limit)` | Read-only | Built (phase 2); built on AWS (phase 6) |
| Actions | `rollback_deploy`, `toggle_feature_flag`, `set_concurrency`, each taking `incident_id` and `approval_id` and checking the approval itself | Mutating: only the `execute` node calls them, after an approval | Built (phase 2); built on AWS (phase 6) |
| Not MCP: memory | `search_runbooks(query)`, `search_incidents(query)`, through the `Retriever` port, filtered to the incident's service and alert type; results unrelated to the query are left out (phase 3, #105) | Read-only | Built (phase 2) |
| Not MCP: lifecycle | `close_incident` is classified as mutating, so the model is never given it. Closing is plain code: the lifecycle's resolve, called by people and by the `verify` node. | Mutating | Built (phase 2) |
| Playwright (development only, in `.mcp.json`) | Browser navigation and page snapshots, for checking dashboard pages | Not part of the product | Used to check the dashboard (phases 0 and 4); its snapshots go to `.playwright-mcp/`, which git ignores |
