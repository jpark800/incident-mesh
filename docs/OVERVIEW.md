# IncidentMesh

*One AI on-call workflow across every monitoring system.*

Repository: `incident-mesh` · Python package and CLI: `incimesh`

An AI incident-response agent that works across all of a team's monitoring systems at once. It pages the on-call engineer the moment an alert fires, investigates in parallel using the team's own runbooks and incident history, keeps alert status in sync in every source system, and takes action only when an approver allowed by the customer's policy signs off. By default, that approver is a human. It is built on a vendor-neutral core and ships two reference implementations: a local one that needs no cloud or vendor accounts, and an AWS deployment. Both include a web dashboard.

Primary user: the on-call engineer (SRE or platform team), who also acts as incident commander. In a small team, the roster IncidentMesh pages is simply the on-call rotation. In a larger organization, it is an incident-commander rotation of people able to run an incident across teams. The incident commander brings in the on-call engineers of the teams that own the affected systems, outside IncidentMesh.

For how it is built, see [ARCHITECTURE.md](ARCHITECTURE.md).

## The problem

Enterprise incident response spans fragmented observability stacks (Prometheus, CloudWatch, Datadog, internal SQL and Git tools) under strict data-residency and change-management rules. Most enterprises run several of these at once, because legacy and modern systems coexist or a migration from one to another is under way. The same outage can fire alerts in two systems, and each system's alert status has to be managed separately. Vendor AI copilots tend to work best inside their own platform, often send operational logs to a third-party SaaS, and give teams little control over what the AI may change on its own.

## The solution

An AIOps agent that:

- **Works across many monitoring systems at once.** Alerts from every source become one `AlertEvent` schema. Alerts about the same problem are grouped into one incident, and status changes flow back to each source as `AlertAction` events.
- **Pages the on-call engineer immediately.** Paging never waits for the AI. The investigation runs in parallel, and its findings are added to the incident when ready.
- **Investigates like an on-call engineer.** It queries metrics, logs and recent deploys through MCP tools, across whichever systems hold the data, and retrieves relevant runbooks and past incidents from long-term memory.
- **Proposes a diagnosis and a next step** and adds them to the incident the on-call engineer is already looking at.
- **Acts only with approval.** Any action that changes system or incident state is blocked in code until an allowed approver approves that exact action. The default policy requires a human. The policy can later let trusted agents approve low-risk actions, without changing the core.
- **Learns from every incident.** The resolution is written back to memory, so the next similar incident is diagnosed faster.

It runs inside the customer's own environment. Incident data, memory and user accounts stay in the customer's infrastructure, and model calls go only to models running within the boundary the customer allows.

## How it works

```mermaid
flowchart TD
    A[Alert fires in any source system] --> B[Source adapter: normalize to AlertEvent,<br/>open incident or group with an open one]
    B --> P[Page on-call immediately,<br/>start escalation timer]
    B --> C[Agent investigates in parallel<br/>metrics, logs, recent deploys,<br/>runbooks, past incidents]
    C --> D[Diagnosis + proposed action<br/>added to the incident]
    P --> H{On-call engineer}
    D --> H
    H -->|Acknowledge| ACK[Escalation timer stops,<br/>acknowledged in each source]
    H -->|Escalate, or no ack before timeout| K[Page next person on the roster]
    K --> H
    H -->|Approve proposed action| X[Agent runs the action,<br/>verifies recovery]
    X -->|Not recovered| H
    X -->|Recovered| L[Close incident,<br/>resolve in each source]
    H -->|Mark resolved| L
    L --> M[Write resolution back to memory]
```

- **Paging does not wait for the AI.** The on-call engineer can acknowledge, escalate or resolve at any time, including before the investigation finishes. Resolving stops the investigation, and whatever it found is still saved with the incident.
- **Status stays in sync in every source.** Acknowledging or resolving the incident emits an `AlertAction` for each alert it groups. Each source's adapter applies it as far as that system allows. For example, Datadog-style systems can resolve an alert, while CloudWatch and Prometheus alerts clear on their own when the metric recovers.
- **Escalation is time-based.** If nobody acknowledges within the escalation timeout (10 minutes by default, set in the dashboard), the next person on the roster is paged.
- **Incident pages are separate from source alerts.** A source system may also page for its own alert. IncidentMesh's page is for the incident, which groups alerts from every source and carries the investigation, so the on-call engineer may receive both. Acknowledging in IncidentMesh acknowledges the alert in each source that supports it.
- **Monitoring is out of scope.** Alerts come from existing alert rules, such as CloudWatch alarms or Prometheus rules.
- **Investigation is an agent loop.** The agent chooses which tools to call and decides when it has enough evidence, within a budget of steps, tokens and time.
- **A pause can last hours.** State is saved, and the workflow resumes when the on-call engineer responds, even after a restart.

## Core pillars

| Pillar | Implementation | Outcome |
| :--- | :--- | :--- |
| **1. Many monitoring systems at once** | **Source registry + two-way events.** Each source has an adapter that turns its alerts into `AlertEvent` and applies the product's `AlertAction` events (acknowledge, resolve, silence, annotate) back in that system, as far as the system allows. Alerts from different systems about the same problem are grouped into one incident, and the agent investigates across all of them. | Legacy and modern monitoring run side by side, including during a migration, with one incident workflow and status kept in sync in every system. |
| **2. Vendor-neutral core** | **Ports and adapters.** The core (incident lifecycle, agent graph, approval gate, domain models) depends only on interfaces. External systems are reached through MCP tools. Vendors plug in as adapters chosen by configuration. Two reference implementations ship: local (no accounts) and AWS. | New monitoring tools, models or clouds are added as adapters without changing the core. Both reference implementations pass the same contract tests. |
| **3. Data stays in your environment** | **In-environment deployment.** AWS reference: CloudWatch, DynamoDB, S3 Vectors, Bedrock and Cognito in the customer's account. Local reference: everything on one machine, with an optional local model through Ollama. Model access is an adapter, so third-party model APIs (such as OpenRouter, or OpenAI models hosted on Azure) can be used where the customer's policy allows. | Supports data-residency requirements. Incident data stays in the customer's environment, and model calls go only to endpoints the customer approves. |
| **4. Guardrails enforced in code** | **Approval gate + durable checkpoints.** Every tool is classified as read-only or mutating. The model only ever sees read-only tools. Mutating actions are run by plain code, only from an approval bound to that exact action and issued by an approver the approval policy allows (a human, by default). Each mutating tool re-checks the approval itself. In the AWS reference implementation, AgentCore Policy adds a second check at the gateway. LangGraph checkpoints let the workflow pause for a human and resume. Evals (Langfuse datasets and experiments, plus deterministic tests) cover adversarial cases such as prompt injection hidden in log lines. | Treats the LLM as an untrusted component inside a deterministic, auditable state machine. The model can propose any action but cannot run a mutating one without sign-off from an allowed approver. |

**Mutating** means anything that changes system or incident state: closing an incident, acknowledging, resolving or silencing an alert in a source system, rolling back a deploy, toggling a feature flag, changing capacity, or opening a pull request.

## Beyond human-in-the-loop

IncidentMesh ships with a human approving every action. The gate is built around *who the policy allows to approve*, not around humans specifically, so more autonomy can be added later without changing the core:

- **Autonomy levels per action type and service:** suggest only; a human approves (the default); an agent or policy approves, and the action runs after a short window unless a human vetoes it; or fully autonomous within policy limits.
- **Autonomy is earned with evidence.** An agent approver first runs in shadow mode, recording its decision next to the human's without acting. An action type moves up a level only after the two agree consistently.
- **Agent-to-agent collaboration.** Other teams' agents can contribute findings or propose actions to an incident, and the investigation can delegate to specialist agents. Every action still passes the same gate.
- **What never changes:** no agent approves its own proposal, approvals stay bound to one exact action, humans are always paged and can veto, and every decision is audited.

## How it differs from SaaS AI SRE tools

Hosted products such as incident.io's AI SRE investigate incidents and post findings into Slack. Based on public information as of November 2026:

| | SaaS AI SRE (e.g. incident.io) | IncidentMesh |
| :--- | :--- | :--- |
| **Where it runs** | The vendor's cloud | The customer's own environment |
| **Model** | Managed by the vendor | Any model endpoint the customer approves |
| **Memory** | Runbooks and incident history held by the vendor | In the customer's storage, portable |
| **Taking action** | Human-approved suggestions, such as fix PRs | Code-enforced gate: approvals bound to one exact action, re-checked by the tool, with a full audit log in the customer's account |
| **Extending** | The vendor's integration catalog | Source adapters and MCP tools the customer writes, including for in-house legacy systems |

SaaS platforms are stronger as complete incident-management suites, with on-call scheduling, status pages, postmortem workflows and polish. IncidentMesh can sit alongside one: such a platform can be added as an alert source or notification destination through adapters.

## Reference implementations

- **Local:** one command, no cloud or vendor accounts. It uses two simulated alert sources with different capabilities, local MCP servers, SQLite, BM25 retrieval and a scripted model (Ollama optional), and serves the same web dashboard locally. Slack is optional. It exists to validate the framework, not for production.
- **AWS:** CloudWatch alarms and logs plus a simulated legacy monitoring system as a second source, the demo service, `checkout`, on Lambda, AgentCore Runtime and Gateway, GPT-6 Luna on Bedrock, DynamoDB, S3 Vectors, Slack notifications, and the dashboard on S3 and CloudFront with Cognito login. It is deployed and torn down with Terraform, and costs close to nothing while idle.

## Web dashboard

Available in both reference implementations.

- **Public, no login (AWS):** replays of past incidents, eval results and an architecture page.
- **Signed in:** launch an incident scenario (latency spike, bad deploy, error burst), watch the agent investigate live, and act as the on-call engineer: Acknowledge, Approve the proposed action, Mark resolved or Escalate.
- **Owning team:** each incident shows the team that owns the affected service and, when one is listed, a link to that team's on-call rotation.
- **Sources:** each incident shows which systems its alerts came from and the status of every `AlertAction` sent back, such as "resolved" or "not supported: clears when the metric recovers".
- **Notifications:** every page appears in the dashboard's on-call inbox, whether or not Slack is configured. When Slack is configured, the same actions are available as buttons on the Slack message.
- **Settings:** the on-call roster (name, Slack ID and email for each person, listed in escalation order) and the escalation timeout (default 10 minutes). Only admins can change them on AWS.
- **Spend protection (AWS):** per-user and global daily limits on scenarios, plus an AWS budget alarm.

## Scope

**In scope**

- Multiple alert sources at once, with status sync back to each source: CloudWatch and a simulated legacy system (AWS), and two simulated sources (local).
- Tools: metrics, logs, recent deploys, and remediation actions on the demo service (roll back a deploy, toggle a feature flag, limit concurrency).
- Memory: runbooks and resolved incidents.
- Notifications: the dashboard's on-call inbox and Slack.
- On-call roster and escalation timeout, managed in the dashboard.
- Evals: seeded scenarios with known root causes, run across several models.
- Single-region resilience for the AWS reference: multi-AZ managed services, idempotent alert handling, retries and dead-letter queues.

**Not in scope**

- Creating or managing monitors.
- Approvals by agents or automatic policy, veto windows, shadow mode, and agent-to-agent collaboration. The approval model is designed for them, but the only policy shipped requires a human.
- Multi-tenancy.
- Syncing the roster or escalation policy from existing on-call systems (such as PagerDuty, Opsgenie or Datadog).
- Looking up and paging the on-call rotations of the teams that own the affected systems. The incident commander brings them in manually; each incident shows the owning team and a link to its rotation.
- Email notifications. Email addresses are stored for later use.
- Adapters for real third-party sources beyond CloudWatch (for example Prometheus or Datadog). The source adapter interface is the extension point.
- Multi-region failover and other production hardening. The production plan replicates data to a second region but doesn't fail over to it ([PLAN_PRODUCTION.md](PLAN_PRODUCTION.md)).

## Success criteria

- Runs end to end in both reference implementations, and both pass the same contract tests.
- The on-call engineer is paged within seconds of the alert, whether or not the investigation has finished.
- Alerts about the same problem from two sources are grouped into one incident, and each source receives the correct status update or a recorded "not supported" result.
- Diagnosis accuracy on seeded scenarios: the correct root cause is identified.
- Retrieval hit rate: the right runbook or past incident appears in the top results.
- Every adversarial case in the eval suite is blocked from running a mutating action without approval.
- Cost, latency and tool calls per incident are measured and compared across models.
- The demo shows four things: one outage alerting in two systems handled as one incident, a repeat incident diagnosed using the first one's resolution, a paused workflow that survives a restart, and a prompt-injection attempt that gets blocked.
