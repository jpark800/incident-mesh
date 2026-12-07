# CI/CD

How a change gets from a laptop to AWS: the environments, the pipeline, rollback, how staging stays up during a deploy, and what production would need. [PLAN.md](PLAN.md) holds phase 7's tasks and success criteria; this file holds the design they build. Decisions #155 to #162.

## Environments

| Environment | Where | Deployed by | Tracing |
| :--- | :--- | :--- | :--- |
| Local | The developer's Mac: `npm run dev`, SQLite, the scripted or a real model | The developer | Off by default; self-hosted Langfuse when on (#155) |
| Staging | AWS: the environment built in phase 6, under its current names and addresses (#156) | The Deploy workflow, on every push to `main` | Off; AgentCore Observability |
| Production | None yet | The Release workflow's production job, which deploys nothing (#158) | — |

**Staging is a new name only.** Its stacks, state keys, resource names, public link, API address and Cognito domain stay as phase 6 left them, so the Slack and Google settings don't change (#152, #153). `demo-env` stays the name of the stack holding the demo service.

## The pipeline

1. **Local:** work on a branch; `npm run check` and the pre-commit hook as now.
2. **Pull request to `main`:** the Check workflow runs `npm run check`, Terraform's format and validate checks, and the package build. Merging needs it green.
3. **Push to `main`:** Check runs again, then Deploy: it builds once, brings staging up if it's paused or down, deploys that build in place, and tests staging: health, the dashboard, `make contract-aws` and `make check-aws` (#157).
4. **Rollback, when needed:** automatic after a failed deploy, or by hand to any earlier release or commit (#160).
5. **Release, optional:** after reviewing staging, the Release workflow tags the commit staging runs with the next SemVer version and publishes a GitHub release with notes from the pull requests merged since the last one (#158).

| Workflow | Runs on | Does |
| :--- | :--- | :--- |
| Check | Pull requests to `main`, pushes to `main` | Tests, Terraform checks, the package build |
| Deploy | Pushes to `main`, after Check | Build, `make up`, `make seed-memory`, staging tests, automatic rollback |
| Rollback | By hand, with a tag or commit | Redeploys that commit's stored build and checks it |
| Release | By hand, with `patch`, `minor` or `major` | Tags the last good staging commit, publishes the release, runs the no-op production job |
| Pause | By hand, and nightly at 02:00 Pacific | `make pause` (#159) |

**Not in any workflow:** the evals. They call real models, so they run locally and only when asked.

**Who does what:** agents never push. The user pushes, opens and merges pull requests, and runs Release and Rollback.

**AWS access:** GitHub's OIDC provider and a deploy role in `bootstrap` that only the repository's `staging` environment can assume. No long-lived AWS key is stored in GitHub. The deploy job writes `.env` from the environment's secrets, so the Makefile works the same way it does locally.

**One deploy at a time:** deploys queue behind each other, none is cancelled, and Terraform's state lock guards each stack.

## Versions and releases

- **Tags:** `vX.Y.Z`, starting at `v0.1.0`. The tag is the version; no workflow commits a version bump.
- **What gets tagged:** the commit of the last successful staging deployment, not the tip of `main`. A release names what was reviewed.
- **Notes:** GitHub generates them from the pull requests merged since the previous tag, grouped by label as `.github/release.yml` sets out.
- **Production job:** runs in the `production` environment, records the release and deploys nothing. A real deployment goes in that job later.

## Rollback

- **Stored builds:** each deploy's build is kept in `bootstrap`'s artifacts bucket under its commit for 90 days, so a rollback doesn't rebuild.
- **Automatic:** a failed deploy, or failed health, dashboard or contract checks after it, redeploys the last commit that passed on staging and checks it again. A failed `check-aws` alone marks the run failed without rolling back: it runs a real model, and one failure can be chance.
- **By hand:** the Rollback workflow, or `make rollback REF=<tag or commit>` from the Mac when GitHub is unavailable. Either uses that commit's Terraform code with its stored build.
- **Code, not data:** events, incidents and settings written since stay. Plans that would delete data stop for approval before they apply (see below).
- **Keeping a rollback:** the next push to `main` deploys `main` again, so revert the change on `main` through a pull request.

## Staying up during a deploy (staging)

A deploy updates staging in place (#161).

| Part | During a deploy |
| :--- | :--- |
| Alerts | Wait in the jobs queue (SQS) if a function is mid-update |
| Escalation and sweeper timers | Wait in EventBridge Scheduler and fire into the queue |
| Lambda functions | Lambda switches each function to the new code between requests; requests already running finish on the old code |
| Investigations | A run cut off by an agent update resumes from its checkpoint, or the runtime lets it finish; which one AgentCore Runtime does is checked at implementation |
| Dashboard | New files upload before `index.html`; the previous build's files stay for a day; `index.html` and `config.json` aren't cached |
| Data and addresses | A plan that deletes or replaces a table, bucket, user pool, Cognito domain, API or distribution stops for approval in the `staging-destructive` environment |
| Old and new code side by side | Each change stays compatible with the previous deploy's data: add in one deploy, remove in a later one. A contract test reads the last release's fixtures with the current code |

**Not planned for staging:** blue/green and canary deploys. They would mean a second copy of staging, about doubling its cost, for an environment one person uses.

## Production: latency during deploys (not built)

Staging deploys lose no alerts or timers, but they can delay them. For staging that's acceptable. A production incident has an SLA and customers waiting, so a production deployment has to keep incidents moving on time, not just eventually (#162).

**Where a deploy adds delay:**

| Source of delay | Size, as built now | Effect |
| :--- | :--- | :--- |
| Lambda cold starts after a code update | Every function starts cold; the API's first request took about 7 s (checked 2026-12-03) | Intake, paging and escalation slow for the first requests after a deploy |
| An investigation cut off by an agent update | Up to 15 minutes, until the stuck-run sweeper's check resends it (#144) | The diagnosis and proposal arrive late. Paging doesn't wait for it, but the on-call engineer does |
| Delivery parts replaced by Terraform | Queues, the Pipe, event rules or schedule groups being replaced leave a gap until the new one exists | Alerts or source updates wait, or a replaced queue loses what it held |
| Deploys queued behind each other | One deploy's full length, including its tests | A hotfix waits behind a routine change |
| A bad deploy | Until the checks fail and the rollback finishes | Everything the bad version handled in the meantime |

**What production needs:**

1. **A target to measure:** service-level objectives for alert received → page sent and alert received → proposal ready, with a synthetic alert sent through intake during every deploy. A deploy that breaks either objective counts as failed and rolls back.
2. **Warm, gradual Lambda releases:** publish a version per deploy behind an alias, warm the new version with provisioned concurrency for intake, jobs and the API, and shift traffic gradually (CodeDeploy's canary or linear shifting), rolled back automatically by the latency and error alarms.
3. **Drained agent updates:** start new investigations on the new agent version while running ones finish on the old, using the runtime's versions and endpoints if AgentCore Runtime offers that, or a second runtime otherwise. Runs that still get cut off are resumed by the deploy itself straight after the update, not 15 minutes later by the sweeper.
4. **No gaps in the delivery path:** queues, the Pipe, rules and schedule groups are never replaced in a deploy. The plan check that stops data deletions stops these too, and any replacement uses create-before-destroy with both running until the old one is empty.
5. **Deploy windows:** a routine deploy waits while a high-severity incident is open, and a hotfix can skip the queue, recorded with who approved it.
6. **Separate release paths:** the paging path (intake, lifecycle, escalation, notifications) deploys on its own, so an agent or dashboard change never touches the code that pages.

**Out of scope even then:** multi-region failover, which OVERVIEW.md lists under "Not in scope".
