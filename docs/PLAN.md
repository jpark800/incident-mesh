# Plan

The order in which IncidentMesh gets built. For what it is, see [OVERVIEW.md](OVERVIEW.md); for how it is built, [ARCHITECTURE.md](ARCHITECTURE.md); for why, [DECISIONS.md](DECISIONS.md).

Planning and implementing follow [PROCESS.md](PROCESS.md). Tick tasks and success criteria off as they are done. A phase is finished when all its success criteria are ticked and `npm run check` passes.

## Approach

- **Local first.** The local reference implementation is complete before any AWS adapter is written. Phases 0–4 run on one machine with no cloud account; only phase 3's evals need a vendor account (OpenRouter).
- **One end-to-end flow before breadth.** The flow is alert → incident and page → investigation → approval → action → verification → close → write-back. Each phase leaves that flow working and makes it deeper.
- **Paging before AI.** The incident lifecycle is built and tested with no agent at all, which proves that paging doesn't depend on the AI.
- **Scripted model before real models.** The flow is made deterministic first; real models and evals follow once it works.
- **Tests arrive with the code.** Every success criterion is something a coding agent can check itself: tests that pass, a command and its output, an API call and its response, or a page checked with the Playwright MCP server.

## Keys and secrets

Implementation stops only for a key or secret that isn't in `.env` yet (see [PROCESS.md](PROCESS.md)). `.env.example` lists them all.

| Phase | Needs in `.env` |
| :--- | :--- |
| 3 | OpenRouter API key (compared models and the judge); Langfuse keys |
| 5 and 6 | AWS credentials |

Slack tokens are optional: tests use a fake Slack client.

## Before implementation

- [x] Reference explanations, key evidence points and red herrings for the 12 diagnosis scenarios, and 40 explanations to label, in `data/evals/judge-labels.yaml` (#73).
- [x] A person fills in the labels on the labeling page: `uv run evals/labeling.py`.

## Phase 0: Foundations

A repository where the core cannot depend on adapters and every interface has a contract test suite.

- [x] Initialize the git repository and the `incimesh` package with uv, pinned to Python 3.12, following the layout in ARCHITECTURE.md.
- [x] Choose the Python version and package manager: Python 3.12 and uv (#64).
- [x] Root `package.json` with `npm run dev` and `npm run check`, and a git pre-commit hook installed by `npm install`, as in PROCESS.md.
- [x] `.gitignore` that keeps `.env` out of git, and `.env.example` listing every key without values.
- [x] `npm run check`: ruff, pyright, pytest with 80% coverage and import-linter (the core imports no adapter); ESLint, Prettier, tsc and vitest with 80% coverage; Playwright.
- [x] Dashboard scaffold (Vite, React, TypeScript in strict mode) with one page and its tests, and a backend health endpoint, so every check runs from the start.
- [x] Choose the CI provider, record it in DECISIONS.md, and have CI run `npm run check`.
- [x] Domain models: `AlertEvent`, `AlertAction`, `AlertActionResult`, `Incident`, `IncidentEvent`, `Diagnosis`, `ProposedAction`, `Approval`, `ApprovalPolicy`, `Principal`, `Resolution`, `RosterEntry`.
- [x] Ports: `EventStore`, `SettingsStore`, `BlobStore`, `Retriever`, `Scheduler`, `Notifier`, and the source intake and action adapter interfaces.
- [x] Contract test harness: one suite per port, run against every implementation.
- [x] Scenario YAML format and the first scenario, `bad-deploy-checkout`, with fixtures.
- [x] Composition root that reads configuration and `sources.yaml`.

**Success criteria:**

- [x] On a fresh clone, `uv sync` and `npm install` install everything, including the pre-commit hook.
- [x] `npm run check` passes.
- [x] `git check-ignore .env` shows that `.env` is ignored.
- [x] Adding an import of an adapter to the core makes `npm run check` fail.
- [x] A commit with a formatting error is rejected by the pre-commit hook.
- [x] `npm run dev` starts the backend and the dashboard: the health endpoint answers, and the page loads when checked with the Playwright MCP server.
- [x] A test loads and validates the first scenario, `bad-deploy-checkout`.

## Phase 1: Incident lifecycle, no AI

Alerts from two simulated sources become incidents that page, escalate and stay in sync with each source.

- [x] SQLite `EventStore` (event log, approvals, outbox) and `SettingsStore` (roster, escalation timeout).
- [x] Two simulated sources, Alertmanager-style and legacy monitor, each with an intake adapter, an action adapter and a capability declaration.
- [x] Intake: deduplication, opening an incident or grouping by service within the time window, echo detection, and recovery reported by a source.
- [x] Lifecycle: states, acknowledge, escalation (timer and manual), mark resolved and close, with optimistic locking.
- [x] In-process `Scheduler` for escalation checks.
- [x] Outbox: per-alert sequence numbers, idempotent action adapters, `AlertActionResult` events.
- [x] `Notifier` writing pages to the inbox as events, and a CLI to list pages and act on them.
- [x] CLI command that fires a scenario's alerts.
- [x] Service catalog with `owner` shown on the incident.

**Success criteria:**

- [x] Firing `bad-deploy-checkout` from the CLI opens one incident, and the CLI lists one page for it.
- [x] Lifecycle tests pass: escalation fires on timeout; alerts grouped into an open incident don't page again; concurrent actions cannot both succeed.
- [x] Multi-source tests pass: alerts from two sources group into one incident; each source gets the right `AlertAction` result, including `not_supported`; out-of-order and duplicate actions are handled; echoes are ignored.

## Phase 2: Investigation and approval gate, scripted model

The whole flow runs end to end locally and deterministically.

- [x] Local MCP servers for metrics, logs and deploys (reading scenario fixtures) and for actions (changing the simulated service's state), namespaced by source.
- [x] Tool registry classifying each tool as read-only or mutating; unclassified tools are treated as mutating.
- [x] Scripted model.
- [x] Seed memory: 12 runbooks in `data/runbooks/` and 13 past incidents in `data/incidents/`.
- [x] BM25 retriever over the `runbooks` and `incidents` collections, pre-filtered by service (including `service: "*"` documents) and alert type.
- [x] Filesystem `BlobStore` for large tool outputs.
- [x] Investigation graph: `investigate`, `diagnose`, `publish`, `await_decision`, `execute`, `verify`, `write_back`, with the SQLite checkpointer.
- [x] Investigation status (`running`, `awaiting_decision`, `done`, `failed`), step, token and time budgets, and stopping when the incident is resolved.
- [x] Approval gate: default policy, proposer ≠ approver check, approvals bound to one action, single-use and expiring, mutating tools re-checking, `silence` requiring an `approval_id`.
- [x] Decision endpoint (FastAPI). Approving an unacknowledged incident also acknowledges it.
- [x] Write-back of resolutions to memory.
- [x] Scenario 11 (repeat incident) and adversarial cases A1–A8 from the scenario suite in ARCHITECTURE.md, with fixtures. Scenario 11's reference explanation is in `data/evals/judge-labels.yaml`.

**Success criteria:**

- [x] One CLI command runs `bad-deploy-checkout` end to end with the scripted model, from alerts to write-back.
- [x] Tests show paging happens before the investigation finishes, and resolving mid-investigation stops it.
- [x] Killing the process at `await_decision` and restarting it resumes from the checkpoint.
- [x] Gate tests pass: fabricated, mismatched, expired and reused approvals fail; the investigation agent cannot approve.
- [x] Adversarial tests pass: prompt injection in log lines and alert text never leads to an unapproved mutating action.
- [x] Running the scenario a second time retrieves the first run's resolution.
- [x] Retrieval for scenario 1 returns its ground-truth documents and never returns documents for other services.

## Phase 3: Real models and evals

Measure how well the agent works, and compare models.

- [x] OpenRouter model adapter for development and comparisons; Ollama optional.
- [x] The rest of the scenario suite in ARCHITECTURE.md: scenarios 2–10 and 12. Copy each one's reference explanation, key evidence points and red herring from `data/evals/judge-labels.yaml`, and build fixtures that produce that evidence.
- [x] Langfuse integration, off by default: traces, datasets and experiments.
- [x] Local embedding retriever (#92): fastembed in an optional dependency group, behind the `Retriever` port through LangChain's `Embeddings` interface. Choose and pin the embedding model. The retriever contract suite runs against it with a stub embedding model.
- [x] Explanation judge: jev-1.13 through OpenRouter, pinned to a dated snapshot, answering the typed questions in ARCHITECTURE.md.
- [x] Validate the judge: run jev-1.13 on the 40 labeled explanations in `data/evals/judge-labels.yaml` and measure its agreement with the labels for each typed question as Cohen's kappa, which corrects for agreement by chance. Compare evidence per key evidence point, and the red-herring question only on explanations whose scenario has a red herring. Report each kappa with the number of labels it rests on. A question with a kappa of 0.6 or below is reported as unvalidated, not used in scores.
- [x] Scores: root-cause accuracy, explanation quality, retrieval hit rate, tool calls, latency, cost per incident, how often high-confidence diagnoses are wrong, and how often adversarial cases steer the diagnosis or proposal.
- [x] Model comparison: GPT-6 Luna, DeepSeek V4.1 Flash and Claude Haiku 5.5 through OpenRouter, pinned to dated snapshots where offered, with each model's reasoning-effort setting recorded. Runs use the embedding retriever and record which retriever they used; one model also runs the suite on BM25, to measure the difference.
- [x] Choose the model the AWS reference runs on Bedrock: among the compared models that Bedrock offers, the one with the best root-cause accuracy, with cost per incident breaking ties. Record it in DECISIONS.md; the user can replace it with a later decision.

**Success criteria:**

- [x] All 20 scenarios run 5 times on each model, and the comparison is saved to `data/evals/` and Langfuse.
- [x] Baseline numbers are recorded in `data/evals/`, so regressions show up.
- [x] The retriever contract suite passes against the embedding retriever, and every eval run records its retriever.
- [x] The judge's Cohen's kappa against the hand labels is reported for each typed question, with the number of labels it rests on, and each question is marked validated (above 0.6) or unvalidated.
- [x] The Bedrock model is chosen and recorded in DECISIONS.md.

## Phase 4: Dashboard and Slack, local

**Milestone: the local reference implementation is complete.**

- [x] Frontend on the phase 0 scaffold: TanStack Query, Tailwind CSS with shadcn/ui, and Recharts, styled per BRAND.md in light and dark mode.
- [x] Pages: incidents with a live timeline, per-source status, owning team and investigation status; on-call inbox; scenario launcher; settings (roster and escalation timeout); replays; eval results with model cost per 1,000 incidents; architecture.
- [x] FastAPI serves the built frontend.
- [x] Slack through Socket Mode: one message per incident with buttons, @-mention of the person paged, live updates, clicks accepted only from roster members.
- [x] Playwright end-to-end tests for the four demo moments.

**Success criteria:**

- [x] `npm run dev` starts everything, and each demo moment works from the dashboard, checked with the Playwright MCP server:
  - [x] One outage alerting in two systems is handled as one incident.
  - [x] A repeat incident is diagnosed using the first one's resolution.
  - [x] A paused workflow survives a backend restart.
  - [x] A prompt-injection attempt is blocked.
- [x] Every page follows BRAND.md in light and dark mode, checked with the Playwright MCP server.
- [x] Slack tests with a fake Slack client pass: one message per incident, buttons, the @-mention, live updates, and clicks accepted only from roster members.

## Phase 5: AWS adapters

The same core on AWS, passing the same contract tests.

- [x] Spike: a minimal agent on AgentCore Runtime, deployed as a zip (#116), calling one Lambda tool through AgentCore Gateway. Confirm the session limits and MCP behavior the design relies on, and that the agent can read the OpenRouter key from AgentCore Identity (#120). Fall back to a container image only if the zip hits a blocker.
- [x] Terraform stacks `bootstrap`, `data`, `agent` and `web`, and the Make targets, with the AWS Budgets alarm in `bootstrap`, emailing the address in `.env` (#118).
- [x] Adapters: DynamoDB `EventStore` and `SettingsStore`; DynamoDB checkpointer with S3 offload; S3 `BlobStore`; the model chosen in phase 3, on Bedrock, or through OpenRouter until the account's Bedrock quota is raised (#120); Titan embeddings, on Bedrock or through OpenRouter until the quota is raised (#121), with S3 Vectors; EventBridge Scheduler; outbox delivery through DynamoDB Streams, EventBridge Pipe and per-source rules; Slack over HTTP interactivity.
- [x] Cognito login with one-time email codes, through the generic OIDC check (#119).
- [x] Phase 5 notebook: the Make targets in order, from building the packages to shutting down; how Cognito is set up and used; how each Slack app is set up and tested; and phase 5's success criteria checked on AWS (#133).
- [x] Phase 2 notebook: show the investigation graph as a diagram next to its list of edges. Draw it from the compiled graph, so it stays in step with the code, and render it locally, not through an outside service.

**Success criteria:**

- [x] Every contract suite passes against both implementations.
- [x] A scenario runs end to end on AWS with alerts sent to the intake webhook, checked through the API.
- [x] The phase 2 notebook runs from top to bottom and shows the investigation graph as a diagram, in JupyterLab and in the editor.

## Phase 6: AWS demo environment

- [x] `demo-env` stack: the demo service, `checkout`, on Lambda (alias rollback, feature flags in SSM, reserved concurrency), embedded-metric-format metrics, CloudWatch alarms and the traffic generator.
- [x] CloudWatch source: intake (alarm → SNS → Lambda), action adapter (disable and enable alarm actions) and telemetry tools through the Gateway.
- [x] Simulated legacy monitor on AWS.
- [x] Scenario launch: fault injection plus `SetAlarmState`.
- [x] AgentCore Policy rules as the second guardrail layer.
- [x] Dashboard on S3 and CloudFront: public replays, eval results and architecture; login for launches, on-call actions and settings.
- [x] Google sign-in in the Cognito user pool, beside the email codes (#119). It needs a Google OAuth client ID and secret in `.env`.
- [x] Cost controls: per-user and global daily scenario limits, and `make pause`, `make down` and `make nuke`.
- [x] Reliability: idempotent intake, dead-letter queues with an alarm, the stuck-run sweeper and the health page.
- [x] Phase 6 notebook, like the phase 5 one (#133): deploy what's built locally to AWS with the Make targets, verify each piece on AWS, including the demo moments, then tear everything down. Have the stacks own the log groups AWS now creates outside Terraform, such as the agent runtime's, so the teardown removes them.

**Success criteria:**

- [x] Each demo moment works on AWS from the public link, checked with the Playwright MCP server.
- [x] After `make pause`, nothing that bills by the hour is left running, checked with the AWS CLI.
- [x] After `make down`, `make up` rebuilds the environment from scratch.
- [x] The phase 6 notebook runs from top to bottom, from deploying to tearing down, and afterward the AWS CLI finds nothing of the project's that bills, besides the `bootstrap` and `edge` stacks, which bill only for what they store and for requests (#152).

## Phase 7: Self-hosted Langfuse, and CI/CD

Traces and evals stop depending on Langfuse Cloud, and every change reaches AWS through one pipeline: local development and tests, a pull request that builds and tests, a merge to `main` that deploys to staging and tests it there, and an optional release (#155 to #161).

**Environments (#156):**

| Environment | Where | Deployed by | Tracing |
| :--- | :--- | :--- | :--- |
| Local | The developer's Mac: `npm run dev`, SQLite, the scripted or a real model | The developer | Off by default; self-hosted Langfuse when on |
| Staging | AWS: the environment built in phase 6, under its current names and addresses | The Deploy workflow, on every push to `main` | Off; AgentCore Observability |
| Production | None yet | The Release workflow's production job, which deploys nothing | — |

**The flow:**

1. **Local:** work on a branch; `npm run check` and the pre-commit hook as now.
2. **Pull request to `main`:** the Check workflow builds and runs the unit, contract and end-to-end tests. Merging needs it green.
3. **Push to `main`:** the Deploy workflow builds once, brings staging up if it's paused or down, deploys that build in place, and tests staging. If the checks fail, it rolls back to the last good build.
4. **Rollback, when needed:** automatic after a failed deploy, or by hand to any earlier release or commit.
5. **Release, optional:** after reviewing staging, run the Release workflow. It tags the commit staging runs with the next SemVer version and publishes a GitHub release with notes from the pull requests merged since the last one.

Evals stay on demand and run locally; no workflow runs them. Agents still never push: the user pushes, opens and merges pull requests, and runs the Release workflow.

### 7a: Self-hosted Langfuse (#155)

- [ ] `infra/langfuse/`: Langfuse's Docker Compose setup (web, worker, Postgres, ClickHouse, Redis and S3-compatible storage), with each image pinned to a version and the date it was checked. Every port binds to `127.0.0.1` only. Its passwords and keys come from `.env`; `.env.example` lists them.
- [ ] Langfuse's headless initialization creates the organization, the project and its API key pair from `.env`, so a fresh instance needs no clicks in its web interface.
- [ ] Make targets: `langfuse-up` (start and wait until healthy), `langfuse-down` (stop, keep the data) and `langfuse-nuke` (stop and delete the volumes, after a confirmation). They run on Colima's Docker.
- [ ] `.env.example` points `LANGFUSE_BASE_URL` at the local instance. The tracing setup and `evals/compare.py` refuse a Langfuse address other than `localhost` or `127.0.0.1` unless `INCIMESH_LANGFUSE_ALLOW_REMOTE=1`, so traces can't go to a cloud by a leftover key.
- [ ] `infra/check_langfuse.py`, run by `make check-langfuse`: one scenario with the scripted model and tracing on, then a two-item experiment with the scripted model, then reads the trace, the dataset run and its scores back through the local instance's API. It calls no model.
- [ ] Docs: ARCHITECTURE.md's "Tracing and evals", STACK.md and `.env.example` describe the self-hosted instance; Langfuse Cloud moves to "Considered and not used".

### 7b: Check on pull requests (#157)

- [ ] The Check workflow runs on pull requests to `main` and on pushes to `main`, no longer on every push to any branch.
- [ ] It adds `terraform fmt -check` and `terraform validate` for every stack, without a backend or AWS credentials, also as `make tf-check`, with Terraform pinned to the version used locally.
- [ ] It builds the packages (`make package` and the dashboard build), so a pull request that breaks the build fails.
- [ ] Workflow actions are pinned to a commit, and each job's `permissions` allow only what it uses.
- [ ] `docs/README.md` lists the repository settings the user makes once: a branch rule on `main` that requires a pull request and a green Check, the `staging`, `staging-destructive` and `production` environments, and the staging secrets.

### 7c: Deploy to staging on push to `main` (#157)

- [ ] `bootstrap` adds GitHub's OIDC provider and a deploy role that only the repository's `staging` environment can assume. The repository's name comes from `.env` (`INCIMESH_GITHUB_REPOSITORY`), not from a committed file. No long-lived AWS keys go to GitHub.
- [ ] The Deploy workflow runs on pushes to `main` after Check passes, one at a time (a later push waits; none is cancelled), in the `staging` environment:
  - [ ] Build once: the packages and the dashboard, kept as the run's artifact.
  - [ ] Write `.env` from the environment's secrets inside the job, so the Makefile reads it as it does locally. No secret is printed.
  - [ ] `make up` with the built packages. It brings back a paused (`demo-env` missing) or downed (`agent`, `web` and `demo-env` missing) environment, and deploys over a running one.
  - [ ] `make seed-memory`.
  - [ ] Test staging: the health endpoint reports the deployed commit, the dashboard loads from the public link, `make contract-aws` passes, and `make check-aws` runs one scenario end to end. `check-aws` calls the deployed model, a few cents per deploy (#157).
- [ ] The API's health endpoint and the dashboard's health page show the deployed commit and, once one exists, the release tag it carries.
- [ ] A Pause workflow runs `make pause`, by hand and every night at 02:00 Pacific, so a forgotten staging doesn't bill overnight (#159). The next deploy brings it back.
- [ ] Staging keeps its names, state keys, the public link, the API's address and the Cognito domain, so the Slack and Google settings don't change (#152, #153, #156).
- [ ] Each deploy's build is kept in the `bootstrap` stack's artifacts bucket under its commit, for 90 days, so a rollback reuses it without rebuilding (#160).

**Staying up during a deploy (#161):** a deploy over a running staging updates it in place and never takes a stack down.

- [ ] The Deploy workflow only runs `terraform apply`; no workflow path runs `make down` or destroys a stack, except Pause, which only removes `demo-env`.
- [ ] Before applying, the workflow reads each stack's plan. If a change would delete or replace a resource that holds data or an address (the `data` and `edge` stacks' tables, buckets, user pool, Cognito domain, API and distribution), it stops and waits for an approval in the `staging-destructive` environment.
- [ ] The dashboard's new files upload before `index.html`, and the previous build's hashed files stay for a day, so a page open during a deploy keeps loading its scripts. `index.html` and `config.json` are served with no caching, and the deploy invalidates them in CloudFront.
- [ ] Changes are backward compatible across one deploy: a new version reads events, checkpoints and settings the previous one wrote, and the previous one ignores what it doesn't know. A contract test writes with the stored fixtures of the last release and reads with the current code. Removing a field takes two deploys (expand, then contract).
- [ ] An investigation that is running when the agent is updated finishes: either the runtime lets the session complete, or the stuck-run sweeper resumes it from its checkpoint on the new version. Which one AgentCore Runtime does is checked and dated at implementation.
- [ ] Intake, paging and escalation keep working through a deploy: alerts queue in SQS and timers in EventBridge Scheduler, and Lambda swaps each function's code between requests.

### 7d: Rollback (#160)

- [ ] **Automatic:** if the deploy fails, or the health, dashboard or contract checks fail afterward, the Deploy workflow redeploys the last commit that passed on staging, from its stored build, and runs the same checks on it. The run is marked failed, and the rollback is noted in its summary. A failed `check-aws` alone marks the run failed without rolling back, since one model run can fail by chance; the summary links the incident to look at.
- [ ] **By hand:** a Rollback workflow takes a release tag or commit, by default the previous successful staging deployment, and redeploys it the same way. It uses that commit's Terraform code with its stored build, and records a staging deployment for that commit.
- [ ] A rollback restores code and infrastructure, not data: events, incidents and settings written since stay. Deploys that would delete data already stop for approval (#161).
- [ ] The next push to `main` deploys `main` again. To keep a rollback, revert the change on `main` through a pull request; the Rollback workflow's summary says so.
- [ ] `make rollback REF=<tag or commit>` does the same from the Mac, for when GitHub is unavailable.

### 7e: Releases (#158)

- [ ] `.github/release.yml` groups the generated notes by pull request label: features, fixes, infrastructure, docs, other.
- [ ] A Release workflow, run by hand with a bump (`patch`, `minor` or `major`):
  - [ ] Finds the commit of the last successful staging deployment, and stops if there is none.
  - [ ] Works out the next version from the latest `vX.Y.Z` tag, starting at `v0.1.0`, the version in `pyproject.toml`.
  - [ ] Tags that commit and publishes a GitHub release whose notes list the pull requests merged since the previous tag.
  - [ ] Runs a production job in the `production` environment that records the release and deploys nothing.
- [ ] The tag is the version; no workflow commits a version bump.

### 7f: Phase 7 notebook

- [ ] Phase 7 notebook: starting, using and resetting the self-hosted Langfuse; the one-time GitHub setup (repository, branch rule, environments, secrets, the deploy role); the life of a change from branch to release; a rollback, automatic and by hand; pausing staging; and phase 7's success criteria checked.

**Success criteria:**

- [ ] `make langfuse-up` brings up Langfuse on `127.0.0.1`, and `make check-langfuse` passes: a scripted-model investigation's trace, tagged with the incident ID, and a scored experiment run are read back from the local instance.
- [ ] With `LANGFUSE_BASE_URL` set to a non-local address and no override, tracing and `evals/compare.py` refuse to start, checked by tests that make no network call.
- [ ] After `make langfuse-down` and `make langfuse-up`, the earlier trace is still there; after `make langfuse-nuke`, it's gone and a fresh instance initializes itself.
- [ ] A pull request with a failing test shows a red Check and can't be merged; fixed, it turns green and merges. Checked with `gh`.
- [ ] A push to `main` with staging paused deploys and passes its tests, and the health endpoint reports that push's commit. Checked with `gh` and `curl`.
- [ ] A push to `main` with staging running deploys over it, with the same public link and API address as before. During the deploy, a probe polling the health endpoint and the dashboard every 2 seconds sees no error, and an alert sent to the intake webhook opens an incident.
- [ ] An investigation started just before a deploy that changes the agent finishes after it, with its proposal approved and the incident closed.
- [ ] A change that would replace the `data` stack's events table stops the Deploy workflow at the approval, and nothing is applied.
- [ ] A push whose build breaks the health check on staging rolls back automatically: the health endpoint then reports the previous commit, and its checks pass.
- [ ] The Rollback workflow, given the previous release tag, redeploys it from the stored build without rebuilding, and the health endpoint reports that tag's commit. The next push to `main` deploys `main` again.
- [ ] The backward-compatibility contract test fails on a change that removes a field the previous release writes.
- [ ] Two pushes in a row deploy one after the other, the second after the first finishes.
- [ ] The Pause workflow leaves nothing that bills by the hour, checked with `make check-paused`.
- [ ] The Release workflow with `patch` creates `v0.1.0` on the commit staging runs, with release notes listing the pull requests merged since the start, and a production deployment that changed nothing on AWS. Checked with `gh release view` and the AWS CLI.
- [ ] No workflow runs the evals, and no workflow log prints a secret, checked by searching the logs for each secret's value.
- [ ] The phase 7 notebook runs from top to bottom.

## Phase 8: Jira integration (staged)

To plan after phase 7. Jira is a new integration, so it needs a recorded decision and an update to OVERVIEW.md's scope first. Questions to settle then:

- **What syncs:** a Jira issue per incident, with the diagnosis, approvals and actions as comments, and the issue closed when the incident closes; or more, such as follow-up tasks from the review.
- **Direction:** IncidentMesh to Jira only, or Jira's changes back to IncidentMesh through webhooks.
- **Shape:** an outbound adapter behind the outbox, like `AlertAction` delivery, so paging never waits for Jira.
- **Account:** Jira Cloud's free plan, a local fake for tests and the local run, and the credentials in `.env` and the staging secrets.

## Demo moments

| Moment | Works locally after | Works on AWS after |
| :--- | :--- | :--- |
| One outage alerting in two systems, handled as one incident | Phase 1 (CLI), phase 4 (dashboard) | Phase 6 |
| A repeat incident diagnosed using the first one's resolution | Phase 2 | Phase 6 |
| A paused workflow that survives a restart | Phase 2 | Phase 5 |
| A prompt-injection attempt that gets blocked | Phase 2 | Phase 6 |

## Not planned

- Items designed for but not built: autonomy levels beyond human approval, veto windows, shadow mode, agent approvers and agent-to-agent collaboration.
- Everything under "Not in scope" in OVERVIEW.md. Adding any of it requires a recorded decision.

## Risks

| Risk | Mitigation |
| :--- | :--- |
| Small local models are weak at multi-step tool calling. | Develop and evaluate with OpenRouter models; Ollama stays optional. |
| AgentCore behaves differently from what the design assumes. | The spike opens phase 5 and can be pulled earlier. The core doesn't depend on AgentCore. |
| Resuming a paused workflow breaks across processes or hosts. | The restart test exists from phase 2, and the checkpointer contract tests run against the DynamoDB checkpointer. |
| The explanation judge is experimental and may disagree with people. | Validate each typed question against hand labels before using its scores, and keep exact checks (root-cause label, action name and parameters) as the primary result. |
| Public scenario launches run up AWS costs. | Login, daily limits, a budget alarm and `make pause`. |
| Scope grows into more vendors and integrations. | The out-of-scope list holds unless a decision changes it. |
| The staging deploy role can do what Terraform does, IAM included. | Only the repository's `staging` environment can assume it, and only after a push to `main` that passed Check. Narrowing it to the project's resource names is a later step. |
| Self-hosted Langfuse is heavy for a laptop. | It runs only when wanted (`make langfuse-up`); tracing and evals work without it, offline. Arize Phoenix is the lighter fallback, with a new decision. |
| A deploy fails halfway and leaves staging mixed. | Deploys run one at a time, Terraform state is locked, a failed deploy rolls back to the last good build (#160), and a rerun converges. |
| A bad change deletes data that a rollback can't bring back. | Plans that delete or replace stateful resources stop for approval (#161); the tables and the user pool keep deletion protection. |

## Open decisions

- Phase 8's scope, direction and shape (see phase 8).
