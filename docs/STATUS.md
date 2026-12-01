# Status

Updated 2026-12-01.

- **Stage:** phase 0 of [PLAN.md](PLAN.md), built and committed. One criterion is left: checking the page with the Playwright MCP server.
- **Done:** the design docs and guidelines in `docs/`; the seed memory (12 runbooks and 13 past incidents) in `data/`; the judge's labeling set, labeled by a person, in `data/evals/judge-labels.yaml`. Phase 0:
  - The git repository and the uv project (Python 3.12), with the layout in ARCHITECTURE.md.
  - Domain models, ports, the scenario format and the first scenario with its fixtures, and the composition root reading `config/local/sources.yaml`.
  - Contract suites for every port. They show as skipped until phases 1 and 2 add the implementations.
  - The dashboard scaffold with one page and a backend health endpoint; `npm run dev` runs both.
  - `npm run check` passes, including on a fresh clone after `uv sync` and `npm install`, and the pre-commit hook rejects badly formatted code. A GitHub Actions workflow runs `npm run check`, but it hasn't run yet, since nothing is pushed.
- **Next:**
  - Check the dashboard with the Playwright MCP server, which `.mcp.json` now configures. It loads in a new Claude Code session once approved.
  - Then phase 1.
- **Open decisions:** the Bedrock model (chosen by rule at the end of phase 3).
