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
- `make local` builds the dashboard and serves it with the API at http://localhost:8000, the way the end-to-end tests run it, with the settings in `.env`. Settings given on the command line win: `INCIMESH_MODEL=scripted make local`.
- `npm run check` runs every check: see [PROCESS.md](PROCESS.md).
- `make clean` deletes build output, test reports and caches. It keeps `.env`, the local state in `.incimesh/` and the installed packages.
- `uv run incimesh --help` lists the CLI commands. `uv run incimesh roster Ana` then `uv run incimesh run bad-deploy-checkout` runs a scenario from alerts to write-back with the scripted model. Local state is kept in `.incimesh/`; delete it to start over.
- [notebooks/phase-2.ipynb](notebooks/phase-2.ipynb) walks through phase 2's tasks and success criteria. Open it with the `.venv` kernel, or run `uv run --with jupyter jupyter lab docs/notebooks/phase-2.ipynb`.

## Traces and evals

Optional. Langfuse runs on this machine, in Docker (#155); nothing goes to Langfuse Cloud. It needs Docker with about 4 CPUs and 16 GiB of memory for its VM, such as Colima.

- `make langfuse-up` adds its passwords and keys to `.env` if they're missing, starts it, and waits until it's healthy, about 1 to 3 minutes. Its web interface is at http://localhost:3100; sign in as `admin@example.com` with `.env`'s `LANGFUSE_LOCAL_USER_PASSWORD`.
- `make check-langfuse` runs two scenarios with the scripted model, traced, as an experiment, and reads them back. It calls no model.
- `INCIMESH_TRACING=langfuse` in `.env` traces each investigation in `npm run dev`. Evals (`evals/compare.py`) use it when the keys are set, and run offline otherwise.
- `make langfuse-down` stops it and keeps the data; `make langfuse-nuke` deletes the data too.
- [notebooks/phase-7.ipynb](notebooks/phase-7.ipynb) walks through it.

## AWS

Needs Terraform 1.11 or later, the AWS CLI signed in to the profile in `.env`, and jq. The stacks are in us-east-2.

- `make up` applies every stack and uploads the dashboard, building the zips first if `dist/` has none; `make package` rebuilds them after a code change. It shows each stack's plan before applying it, and stops if the `edge` or `data` plan would delete or replace data or an address; `ALLOW_DESTRUCTIVE=1 make up` goes on anyway (#174). The first run creates the Terraform state bucket and the budget alarm, and SES emails `INCIMESH_SENDER_EMAIL` a link to verify it; Cognito's user pool waits for that.
- `make seed-memory` adds the seed memory to S3 Vectors. Run it once after the first `make up`.
- Admins, who can change settings and the roster, are added in AWS, with the AWS CLI or the Cognito console. Part 10 of [notebooks/phase-6.ipynb](notebooks/phase-6.ipynb) has the commands and the console steps, and the steps to bring the demo up, pause it and take it down.
- `make check-aws` runs one scenario end to end through the deployed API. It calls the deployed model.
- Slack is optional. Create the AWS app from `config/aws/slack-app.yaml`, with the edge stack's `api_url` in its request URL, which stays the same when the other stacks are rebuilt (#152), add its bot token and signing secret to `.env` as `.env.example` describes, and run `make up`. Each person's Slack member ID goes in the roster.
- `make pause` stops the demo between sessions, `make down` destroys everything but `bootstrap`, `edge` and `data`, and `make nuke` destroys everything. `edge` keeps the public link and the API's address.

See "Infrastructure (Terraform)" in [ARCHITECTURE.md](ARCHITECTURE.md) for every target. [notebooks/phase-5.ipynb](notebooks/phase-5.ipynb) runs the targets in order on your account, with Cognito's and Slack's setup and tests; it shuts the stacks down only with `TEAR_DOWN = True`.

## Signing in to the demo (AWS)

The dashboard's address isn't in the repository, which keeps staging's addresses out of public files. Whoever runs the demo shares it; `terraform -chdir=infra/terraform/web output -raw dashboard_url` prints it.

**What you can do:**

| Who | What they can do |
| :--- | :--- |
| Anyone, signed out | Read incidents, replays, eval results, the architecture and the health page |
| Signed in | Also launch scenarios and act on incidents. Approving a change needs a place on the roster (#142). Launches are limited to 10 a person and 50 for everyone together, per UTC day (#143) |
| The `admin` group | Also change settings, the roster included, with no launch limit of their own |

**Signing in:**

1. Open the dashboard and click **Sign in**, at the top right.
2. On the sign-in page, choose **Sign in with Google**, or type your email and then the code emailed to you. A code works for 15 minutes. Look in the spam folder too: SES sends it, not your mail provider (#131).
3. The header shows "Signed in as" your email, with **Sign out** next to it.

**Who can sign in:**

- **With Google:** the first sign-in makes your account.
- **With an email code:** only with an account an admin made, since the user pool takes no sign-ups (#127). While SES is in its sandbox, codes reach only addresses verified in SES (checked 2026-12-12); `aws sesv2 create-email-identity --email-identity <address>` emails an address a link to verify it.
- **The same address both ways:** a Google account and an email-code account with the same address are two users. The roster matches either by its email.

**Becoming an admin:** admins are made in AWS, with the AWS CLI or the Cognito console. "Managing admins" in Part 10 of [notebooks/phase-6.ipynb](notebooks/phase-6.ipynb) has the steps, and the command that makes an email-code account. A change of group shows after you sign out and back in.

**While the demo is paused,** launching is off until a deploy or `make up` brings `demo-env` back (#143). Reading and signing in still work.

## CI/CD (GitHub)

GitHub Actions checks each pull request, and deploys each push to `main` to staging, rolling back if the deploy or its checks fail. Rollback, Release and Pause run by hand from the Actions tab. Agents push branches and open pull requests; you merge them (#167). [CICD.md](CICD.md) has each workflow, releases and hotfixes, rollback, and the GitHub settings made once.

## License

IncidentMesh is source-available, not open source, under the [Business Source License 1.1](../LICENSE). Anyone may copy, change and run it for non-production use, such as trying it out, testing and development. Production use needs a license from the Licensor. Each version becomes available under the Apache License 2.0 four years after it's published (#197).
