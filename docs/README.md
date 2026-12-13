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

GitHub Actions runs the pipeline in [CICD.md](CICD.md). The repository is public (#166). Agents push feature and `hotfix/*` branches and open pull requests; you merge them (#167).

- **Check** runs on pull requests into `main` and `hotfix/*` and on pushes to them: `npm run check`, the package build, `make tf-check`, which runs Terraform's format and validate checks for every stack with no AWS access, and `make compat`, which has the last release and this code each finish an incident the other started (#175). The branch rule requires its `Check` job.
- **Deploy** runs after Check passes on a push to `main` or `hotfix/*`, and deploys Check's build to staging: `make deploy`, `make seed-memory`, then `make check-staging`, `make contract-aws` and `make check-aws` (#157). One deploy or pause runs at a time; later ones wait (#173). A plan that would delete or replace data or an address waits for your approval in `staging-destructive` (#174). If the deploy or its health, dashboard or contract checks fail, it rolls staging back to the last commit that passed; a failed `check-aws` alone names its incident instead (#179).
- **Rollback** redeploys an earlier commit, by hand from the Actions tab: a release tag or commit, or empty for the commit that passed before the one staging runs. It asks for your approval if it would delete or replace data. `make rollback REF=<tag or commit>` does the same from the Mac. The next push to `main` deploys `main` again, so to keep a rollback, revert the change on `main` (#160, #180).
- **Release** tags what staging runs, by hand from the Actions tab, on `main` or a `hotfix/*` branch, with `patch`, `minor` or `major`. It puts the next `vX.Y.Z` tag on the last successful staging deployment, publishes a GitHub release with notes from the pull requests merged since the last one, and records the release in `production`, deploying nothing. It refuses `patch` over a pull request labeled `feature`, and all but `major` over one labeled `breaking`. On a hotfix branch it takes `patch` only, and opens the pull request back to `main`. `make release-plan [BUMP=patch] [BRANCH=main]` shows what it would do (#158, #163, #183, #184).
- **Pause** runs `make pause` by hand from the Actions tab. It has no schedule (#159, #196).
- **Logs:** the workflow logs are public, so Deploy, Rollback and Pause show only whether each step passed. `make ci-logs RUN=<run ID>` lists a run's step logs in the artifacts bucket, and `make ci-logs RUN=<run ID> STEP=<attempt>/<step>` prints one (#169).

**One-time settings,** in the repository's Settings on GitHub, after the first push of `main`:

1. **Branch rule:** under Rules, Rulesets, add a branch ruleset for `main` and `hotfix/**`, active, with no bypass list. Turn on "Require a pull request before merging" (0 approvals: GitHub doesn't let you approve your own pull request; allowed merge methods: merge commit only, #168), "Require status checks to pass" with the `Check` check, and "Block force pushes". Leave deletions allowed: GitHub never deletes the default branch, and a hotfix branch is deleted once merged.
2. **Environments:** under Environments, add `staging`, with deployment branches and tags limited to the selected branches `main` and `hotfix/**`. Add `staging-destructive` with the same branches and yourself as a required reviewer (#174). Add `production` with the same branches and the tag pattern `v*`: Release records each release there (#184).
3. **AWS access and secrets,** on this machine: set `INCIMESH_GITHUB_REPOSITORY` in `.env` to the repository's `owner/name`, run `make bootstrap` to add the deploy role (#172), then `make github-secrets`. It copies the deploy's settings from `.env` into `staging`, with the role's ARN as `AWS_DEPLOY_ROLE_ARN` and the region as the `AWS_REGION` variable, and prints no value. If gh refuses, give its token the repository's Environments permission (read and write). Run it again after changing one of those settings in `.env`.
4. **Labels and pull requests:** run `make github-labels` to add the labels that Release checks and its notes group by (#184). Under Settings, Actions, General, Workflow permissions, turn on "Allow GitHub Actions to create and approve pull requests", so Release can open a hotfix's pull request back to `main`. Pull requests need no approval (step 1), so this lets the workflow approve nothing that matters.
