# Stack

The technologies IncidentMesh uses. For how they fit together, see [ARCHITECTURE.md](ARCHITECTURE.md); for why each was chosen, the decision numbers refer to [DECISIONS.md](DECISIONS.md).

Library versions are pinned in `uv.lock` and `package-lock.json`, not here. Model names and IDs were checked in November 2026.

## Core

Used by both reference implementations.

| Purpose | Technology | Notes |
| :--- | :--- | :--- |
| Language | Python 3.12 | Package and CLI: `incimesh` (#64) |
| Python version, virtual environment, dependencies and lockfile | uv | `pyproject.toml` and `uv.lock`; tools and tests run with `uv run` (#64) |
| Domain models | Pydantic | |
| Investigation graph | LangGraph | Interrupts for pausing; its checkpointer interface is a port (#25) |
| Model interface | LangChain chat models | Used as the model port (#25) |
| Tool seam | MCP, through the Python MCP SDK | Tools namespaced by source (#26); they reach the graph as LangChain tools (#84) |
| API and local server | FastAPI | Decision endpoint, dashboard API, and serving the built frontend locally |
| Approval policy language | Cedar (candidate) | Same language as AgentCore Policy, so rules could be shared |
| Configuration | YAML | `config/<profile>/sources.yaml` (sources and service catalog) and scenario files (#77) |
| Notifications | Slack, through `slack_sdk` | Optional destination; the dashboard inbox always works (#35, #107) |
| Tracing interface | OpenTelemetry | Langfuse and AgentCore Observability receive the traces |

## By implementation

| Purpose | Local | AWS |
| :--- | :--- | :--- |
| Alert sources | Two simulated sources (Alertmanager-style, legacy monitor) | CloudWatch alarms → SNS → Lambda; simulated legacy monitor on Lambda (#47) |
| Telemetry and action tools | Local MCP servers reading scenario fixtures | AgentCore Gateway with IAM inbound auth → one tools Lambda running the same MCP servers (#138) |
| Agent hosting | One Python process | AgentCore Runtime, deployed as a zip of code and dependencies, without a container image (#12, #116) |
| Other compute | Same process | Lambda for the API (with the intake webhook, decisions and Slack's clicks), jobs and action adapters; tools from phase 6 (#125) |
| Model | Scripted fake model (default), scripted in the scenario file (#88); OpenRouter through `langchain-openrouter` (#93); Ollama through `langchain-ollama` (optional) | GPT-6 Luna on Bedrock, chosen by the model comparison (#59, #103), through OpenRouter until the account's Bedrock quota is raised (#120); OpenRouter or other endpoints where policy allows (#20, #31) |
| Retrieval | BM25, written in-house (default) (#40, #83); embeddings with fastembed running `jinaai/jina-embeddings-v2-small-en`, with the cross-encoder `Xenova/ms-marco-MiniLM-L-6-v2` dropping unrelated results, selectable and used by the model comparison, in an optional dependency group (#92, #97, #105) | Titan Text Embeddings V2 at 1,024 dimensions + S3 Vectors (#21), with Titan through OpenRouter, served by Amazon Bedrock, until the account's Bedrock quota is raised (#121); the local cross-encoder, bundled in the agent's zip, drops unrelated results (#122) |
| Workflow checkpoints | SQLite (`langgraph-checkpoint-sqlite`) | DynamoDB via `DynamoDBSaver` (`langgraph-checkpoint-aws`), S3 offload for large checkpoints (#17) |
| Event log, approvals, outbox, settings | SQLite | DynamoDB |
| Large tool outputs | Local filesystem | S3 |
| Escalation timers and investigation jobs | Jobs in SQLite, run by the server's worker loop; investigations on a thread pool (#80, #85) | An SQS FIFO queue, one message group per incident, read by a jobs Lambda that sends investigations to the agent; EventBridge Scheduler one-time schedules send timers to the queue, such as escalation checks and the stuck-run sweeper's checks (#124, #144), with a dead-letter queue of their own (#145) |
| Operator alerts | — | One CloudWatch alarm over the dead-letter queues, emailing the operator through an SNS topic (#145) |
| `AlertAction` delivery | In-process worker reading the outbox | DynamoDB Streams → EventBridge Pipe → event bus → per-source rules, with dead-letter queues |
| Slack connection | Socket Mode, through `slack_sdk`'s `SocketModeClient` (#107) | HTTP interactivity through API Gateway, with a second Slack app (#132) |
| Secrets | `.env` file, kept out of git; `.env.example` lists the keys | SSM Parameter Store for Slack's secrets and the intake webhook's token; AgentCore Identity for the OpenRouter key, which the agent and the Lambdas each read with their own workload identity (#120, #123) |
| Auth | Off (single local user) | Cognito through a generic OIDC check, signing in through managed login with one-time email codes, and Google once its OAuth client is in `.env` (#27, #119, #142) |
| Dashboard hosting | Served by FastAPI | S3 + CloudFront, which also sends `/api/*` to the API on API Gateway + Lambda (#142) |
| Tracing | Off by default; the self-hosted Langfuse when on (#155) | Off; AgentCore Observability (traces to CloudWatch) |
| Second guardrail layer | — | AgentCore Policy at the Gateway, in `ENFORCE` mode, with Cedar rules on callers, services and parameter limits (#16, #139) |

## Dashboard

| Purpose | Technology |
| :--- | :--- |
| Build and language | Vite, React, TypeScript in strict mode (#39) |
| Data fetching and polling | TanStack Query |
| Routing | React Router (#109) |
| Styling and components | Tailwind CSS, shadcn/ui (on `radix-ui` and the `cn` class helper), themed per [BRAND.md](BRAND.md) in light and dark mode (#109) |
| Fonts | Instrument Sans, Instrument Serif and JetBrains Mono, from Google Fonts |
| Charts | Recharts: the metric chart and the eval results |
| Login | `react-oidc-context` on `oidc-client-ts` (provider-agnostic OIDC client, code flow with PKCE; #142) |

## AWS demo environment

| Purpose | Technology |
| :--- | :--- |
| Demo service (`checkout`) | Lambda with a `live` alias for rollback (#41) |
| Faults | Played from the scenario's fixtures, written to S3 at launch; the state comes from the alias, the flags and reserved concurrency (#134) |
| Feature flags | SSM Parameter Store |
| Metrics | CloudWatch embedded metric format, high resolution |
| Traffic generator | Lambda, run each minute for 30 minutes after a launch by an EventBridge Scheduler schedule (#134) |
| Simulated legacy monitor | Lambda behind a public function URL, with its own DynamoDB table and an API key in SSM Parameter Store (#140) |

## Infrastructure and delivery

| Purpose | Technology |
| :--- | :--- |
| Infrastructure as code | Terraform, split into `bootstrap`, `edge`, `data`, `agent`, `web` and `demo-env` stacks (#38, #152) |
| Terraform state | S3 with native state locking |
| Cost alarm | AWS Budgets, in the `bootstrap` stack (#118) |
| Build and log storage | The `bootstrap` stack's artifacts bucket: each deploy's build and the deploy workflows' logs, for 90 days, and a record of each commit that passed on staging (#160, #169, #177) |
| AgentCore Policy | Terraform's AgentCore Policy resources, with Cedar policies (#117) |
| AWS region | us-east-2 (#121) |
| Lambda and agent packages | Zips in S3, built by `infra/package.sh`: dependencies for arm64 Linux by `uv pip install --python-platform aarch64-manylinux_2_28` (#116, #129). The agent's zip adds fastembed and the cross-encoder (#122) |
| Local setup and development | `uv sync` and `npm install`; `npm run dev` starts the backend and the dashboard; `make local` serves the built dashboard with the API. macOS or Linux; Windows isn't supported for local dev (#69) |
| Deploy and teardown | Make targets (`make up`, `make deploy`, `make pause`, `make down`, `make nuke`, plus `make package`, `make deploy-agent`, `make dashboard`, `make seed-memory`, `make check-staging`, `make check-aws`, `make contract-aws`, `make plan-check`, `make rollback` and `make tf-check`); the plan check, the dashboard upload and the rollback's choice of commit are Python in `incimesh/deploy/` (#171, #174, #177) |
| CI | GitHub Actions: the Check workflow runs `npm run check`, the package build, `make tf-check` and `make compat` on pull requests into `main` and `hotfix/*` and on pushes to them (#76, #157, #175) |
| CD | GitHub Actions: after a push passes Check, the Deploy workflow deploys Check's build to staging with the Make targets, and rolls back if the deploy or its checks fail; the Rollback workflow redeploys an earlier commit by hand; the Release workflow tags the last successful staging deployment and publishes a GitHub release by hand; the Pause workflow pauses staging by hand (#157, #159, #173, #179, #180, #183, #196). AWS access through GitHub's OIDC provider and a deploy role, with no stored key (#172) |
| Editor (VS Code or Cursor) | Workspace settings in `.vscode/`: the Ruff extension formats on save and lints, and Pylance or Cursor's pyright checks types, all from `pyproject.toml`. Pylint, mypy and Black are off for this project (#79) |

## Testing and evals

| Purpose | Technology |
| :--- | :--- |
| Every check | `npm run check` at the repo root; a git pre-commit hook, which `npm install` sets up, runs the format, lint, type and unit test checks ([PROCESS.md](PROCESS.md), #67) |
| Python lint and format | ruff |
| Python type checks | pyright |
| Python tests (contracts, lifecycle, approval gate, adversarial cases, restart, eval code) | pytest, 80% coverage. The AWS adapters' contract suites run against moto by default, and against AWS with `make contract-aws`, on 4 pytest-xdist workers (#181); moto has no S3 Vectors queries, so a fake following the documented rules stands in. moto runs without Docker, so it records Lambda invocations without running them, and the tests call the demo service's and the legacy monitor's handlers directly. The AgentCore Policy statements are tested with Cedar's own engine, through `cedarpy` (#139) |
| Architecture rule: the core imports no adapter | import-linter |
| TypeScript lint and format | ESLint, Prettier |
| TypeScript type checks | tsc, strict mode |
| TypeScript unit tests | vitest with Testing Library, 80% coverage |
| Phase walkthroughs | Jupyter notebooks in `docs/notebooks/`, run on the project's `.venv` kernel (`ipykernel` is a dev dependency). ruff lints and formats them; `npm run check` doesn't run them. The phase 2 notebook lays out the investigation graph with grandalf, a dev dependency (#130) |
| End-to-end tests | Playwright, against the built dashboard with a backend per test (#112); agents also check pages with the Playwright MCP server, configured in `.mcp.json` |
| Traces, eval datasets, experiments, model comparison | Langfuse 4.94.0, self-hosted with Docker Compose on Colima (checked 2026-12-07), through its Python SDK and LangChain callback handler (#32, #98, #155) |
| Explanation judge | jev-1.13 (`typesafe/jev-1.13-20260917`) through OpenRouter's Decisions API; scores recorded in Langfuse; validated against the hand labels per question (#61, #101) |
| Models compared | GPT-6 Luna (`openai/gpt-6-luna-20260922`, served by OpenAI), DeepSeek V4.1 Flash (`deepseek/deepseek-v4.1-flash-20260910`, served by Fireworks) and Claude Haiku 5.5 (`anthropic/claude-haiku-5.5-20261007`, served by Anthropic), all through OpenRouter at reasoning effort `low` (#59, #95, #96) |

## To decide

- **Production's second region (#193, #194):** where production's data is replicated and its standby runs, in a region that offers every AgentCore service used. Chosen when production is planned.
- **Production's domain (#194):** failover routing needs a domain of its own in Route 53. Staging keeps AWS's default addresses.

## Considered and not used

| Technology | Instead | Decision |
| :--- | :--- | :--- |
| Supabase | DynamoDB | #17 |
| Aurora with pgvector | S3 Vectors | #21 |
| AgentCore Memory | Retrieval under our own control | #14 |
| promptfoo | Langfuse, plus pytest | #32 |
| Langfuse Cloud | The self-hosted Langfuse | #155 |
| Clerk | Cognito; Clerk remains a configuration swap | #27 |
| ECS for the demo service | Lambda | #41 |
| Container image in ECR for the agent | A zip, through AgentCore Runtime's direct code deployment | #116 |
| mypy | pyright | #79 |
| Pylint | ruff | #79 |
| Black | ruff format | #79 |
