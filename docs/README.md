# IncidentMesh

An AI incident-response agent that works across several monitoring systems at once. See [OVERVIEW.md](OVERVIEW.md) for what it is and [STATUS.md](STATUS.md) for where the work stands.

## Setup

Needs uv, Node.js and git, on macOS or Linux.

```
uv sync
npm install
cp .env.example .env
```

## Commands

- `npm run dev` starts the backend and the dashboard, at http://localhost:5173. Slack is optional; `.env.example` lists what it needs.
- `npm run check` runs every check: see [PROCESS.md](PROCESS.md).
- `uv run incimesh --help` lists the CLI commands. `uv run incimesh roster Ana` then `uv run incimesh run bad-deploy-checkout` runs a scenario from alerts to write-back with the scripted model. Local state is kept in `.incimesh/`; delete it to start over.
- [notebooks/phase-2.ipynb](notebooks/phase-2.ipynb) walks through phase 2's tasks and success criteria. Open it with the `.venv` kernel, or run `uv run --with jupyter jupyter lab docs/notebooks/phase-2.ipynb`.
