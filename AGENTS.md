# AGENTS.md

Instructions for coding agents working in this repository. `CLAUDE.md` only imports this file, so make changes here.

## Project

IncidentMesh is an AI incident-response agent that works across several monitoring systems at once. Repository: `incident-mesh`. Python package and CLI: `incimesh`. The project was formerly called Aegis Ops; don't use the old name.

- [docs/OVERVIEW.md](docs/OVERVIEW.md): what it is and why. Technology-neutral where possible.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how it is built.
- [docs/DECISIONS.md](docs/DECISIONS.md): numbered log of decisions and the reasons for them.
- [docs/PLAN.md](docs/PLAN.md): build order, phases and success criteria for the product's features.
- [docs/PLAN_PRODUCTION.md](docs/PLAN_PRODUCTION.md): the productionization plan: CI/CD, with the Jira integration, observability, security and secrets, and data governance and safety as future phases.
- [docs/CICD.md](docs/CICD.md): environments, the CI/CD pipeline, releases, rollback, and deploying without downtime.
- [docs/STACK.md](docs/STACK.md): the technologies used, per implementation.
- [docs/STATUS.md](docs/STATUS.md): where the work stands.

## Guidelines

- **Setup, checks, planning, implementing and commits:** follow [docs/PROCESS.md](docs/PROCESS.md).
- **Code:** follow [docs/CODE_STANDARDS.md](docs/CODE_STANDARDS.md). Python is 3.12; add dependencies with `uv add`.
- **The dashboard's look:** follow [docs/BRAND.md](docs/BRAND.md) for fonts, colors, surfaces and tone, in light and dark mode.

## Working on the docs

- **Where files go.** Docs, including the README, go in `docs/`; only `AGENTS.md`, `CLAUDE.md` and `LICENSE` stay at the root. Seed memory goes in `data/runbooks/` and `data/incidents/`; eval data goes in `data/evals/`. Configuration goes in `config/<profile>/`, and scenarios in `scenarios/` with their fixtures in `scenarios/fixtures/<id>/`.
- **Keep the docs consistent.** When a decision changes, update OVERVIEW.md, ARCHITECTURE.md, CICD.md, STACK.md, PLAN.md and PLAN_PRODUCTION.md where they are affected, and add a row to DECISIONS.md. When something a diagram in `docs/diagrams/` shows changes, update that diagram too. When a phase 0 or later choice settles an item under "To decide" in STACK.md, move it into the right table.
- **Keep STATUS.md current,** including its HTTP API, CLI and MCP tables, when an endpoint, command or tool is added or changed.
- **DECISIONS.md is append-only.** New rows go at the end, numbered in sequence, under a dated heading, with a reason. To reverse a decision, add a new row saying what it replaces and mark the old row "Superseded by #N". Don't delete old rows.
- **Claims rest on the architecture.** Don't claim what evals "prove", compliance, or anything the design doesn't enforce in code.
- **Seed memory is eval ground truth.** Changing a runbook or past incident can change eval results, so update the retrieval ground-truth table in ARCHITECTURE.md in the same change. Adversarial content never goes in `data/runbooks/` or `data/incidents/`; it belongs in scenario fixtures.
- **Judge labels belong to people.** Agents never write the labels in `data/evals/judge-labels.yaml` or edit its references: labels only hold for the text they were made against.
- **Vendor facts are dated.** Platform limits and tool support are marked with when they were checked. Check them again before changing them.
- **Style:** plain, short sentences; bold lead-ins on bullets; tables for comparisons; no marketing language.

## Invariants

Don't weaken these in code or docs without a recorded decision.

- No mutation without an approval the policy allows. The default policy requires a human on the roster.
- The model never sees mutating tools. Only plain code (the `execute` node and the incident lifecycle) calls them. An unclassified tool is treated as mutating.
- No principal approves its own proposal. This is checked in code, independent of policy.
- Approvals are bound to one exact action (incident ID, action name and a hash of its parameters), single-use and expiring. Each mutating tool re-checks the approval itself. `silence` requires an `approval_id`.
- Paging never waits for the AI. The incident lifecycle is plain code, separate from the investigation graph, and IncidentMesh always pages for the incident.
- The core never imports vendor code (import-linter enforces this) and never calls a source system directly. Alerts come in as `AlertEvent`; status goes out as `AlertAction` through the outbox.
- Graph state stays small; large tool outputs go to the `BlobStore`. The dashboard reads the event log, never checkpoints.
- Every decision, approval, action and `AlertActionResult` is written to the event log.

## Building

- **Ports and adapters, one composition root.** Configuration selects adapters and sources. Don't branch on vendor inside the core.
- **Vendor code goes in a vendor subpackage,** such as `incimesh/app/aws/`. The package's vendor-neutral modules don't import it. Do the same in `mcp_servers/` if a vendor-specific server is ever needed.
- **Reuse existing interfaces.** LangChain's chat-model and LangGraph's checkpointer interfaces are the ports. Write a new interface only where none exists.
- **MCP is the tool seam.** Tools are namespaced by source (`cloudwatch-prod.query_metrics`).
- **Contract tests for every interface,** run against every implementation, including each source's intake and action adapters.
- **The local run needs no cloud or vendor accounts.** The scripted model is the stub model every test uses, and it makes the full flow deterministic.
- **One scenario YAML** drives the local simulator, AWS fault injection and the evals.
- **Tests and evals:** pytest for exact pass/fail checks (contracts, approval gate, adversarial cases); Langfuse for traces, eval datasets and model comparisons. Evals call real models, so they run only when asked, never in `npm run check` or the pre-commit hook.

## Scope

Out-of-scope items are listed in OVERVIEW.md; don't build them without a recorded decision. Prefer depth on the end-to-end flow (alert → page → investigate → approve → verify → write back) and its evals over adding vendors or integrations.

## Terms

- **On-call engineer:** the person IncidentMesh pages, who also acts as incident commander. The roster is that rotation.
- **Mutating:** anything that changes system or incident state. See the definition in OVERVIEW.md.
- **Incident state vs investigation status:** kept separate. The incident state says who owns the incident; the investigation status says what the agent is doing.
- **`AlertEvent`** (inbound alert), **`AlertAction`** (outbound status change), **`AlertActionResult`** (the adapter's report on applying it).
