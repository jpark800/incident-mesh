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

- `npm run dev` starts the backend and the dashboard.
- `npm run check` runs every check: see [PROCESS.md](PROCESS.md).
- `uv run incimesh --help` lists the CLI commands, such as `incimesh fire bad-deploy-checkout`.
