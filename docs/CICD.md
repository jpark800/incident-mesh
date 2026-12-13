# CI/CD

How a change gets from a laptop to AWS: the environments, the pipeline, rollback, how staging stays up during a deploy, and what production would need. [PLAN_PRODUCTION.md](PLAN_PRODUCTION.md) holds phase P1's tasks and success criteria; this file holds the design they build. Decisions #155 to #163.

## Environments

| Environment | Where | Deployed by | Tracing |
| :--- | :--- | :--- | :--- |
| Local | The developer's Mac: `npm run dev`, SQLite, the scripted or a real model | The developer | Off by default; self-hosted Langfuse when on (#155) |
| Staging | AWS: the environment built in phase 6, under its current names and addresses (#156) | The Deploy workflow, on every push to `main` | Off; AgentCore Observability |
| Production | None yet | The Release workflow's production job, which deploys nothing (#158) | — |

**Staging is a new name only.** Its stacks, state keys, resource names, public link, API address and Cognito domain stay as phase 6 left them, so the Slack and Google settings don't change (#152, #153). `demo-env` stays the name of the stack holding the demo service.

## The pipeline

![The pipeline in three lanes: the Mac, GitHub and AWS. A pull request runs Check; the user merges; after a push passes, Check calls Deploy with its build, which checks the plans, waits for an approval only when a plan deletes data or an address, deploys to staging and tests it. Pause, Rollback and Release are started by hand. Release records each tag in production and deploys nothing; production on AWS isn't built yet.](diagrams/cicd.svg)

How a change moves from the Mac through GitHub to AWS. Solid parts are built (P1a to P1d). The dashed production box isn't: Release records each tag in GitHub's `production` environment and deploys nothing.

1. **Local:** work on a branch; `npm run check` and the pre-commit hook as now.
2. **Pull request to `main`:** the Check workflow runs `npm run check`, Terraform's format and validate checks, and the package build. Merging needs it green.
3. **Push to `main`:** Check runs again, then Deploy: it builds once, brings staging up if it's paused or down, deploys that build in place, and tests staging: health, the dashboard, `make contract-aws` and `make check-aws` (#157).
4. **Rollback, when needed:** automatic after a failed deploy, or by hand to any earlier release or commit (#160).
5. **Release, optional:** after reviewing staging, the Release workflow tags the commit staging runs with the next SemVer version and publishes a GitHub release with notes from the pull requests merged since the last one (#158).

| Workflow | Runs on | Does |
| :--- | :--- | :--- |
| Check | Pull requests to `main` and `hotfix/*`, pushes to them | Tests, Terraform checks, the package build, the compatibility check with the last release (#175); after a push that passes, Deploy |
| Deploy | Called by Check after a push to `main` or a `hotfix/*` branch passes (#173) | The plan check, `make deploy` with Check's build, `make seed-memory`, staging tests, automatic rollback |
| Rollback | By hand, with a tag or commit, or empty for the previous commit that passed | Plans that commit, waits for an approval if the plan is destructive, redeploys its stored build and checks it, and records a staging deployment (#180) |
| Release | By hand, with `patch`, `minor` or `major` | Tags the last good staging commit, publishes the release, runs the no-op production job. From a hotfix branch: `patch` only, and it opens the pull request that brings the fix back to `main` |
| Pause | By hand | `make pause` and `make check-paused` (#159). It has no schedule: GitHub never started a scheduled run in this repository (#196) |

**Not in any workflow:** the evals. They call real models, so they run locally and only when asked.

**Repository:** public on GitHub, since GitHub Free configures environments only for public repositories (#166). Its name is in `.env`, not in a committed file.

**Who does what:** agents push feature and `hotfix/*` branches and open pull requests, and never push to `main` or merge into it (#167). The user merges pull requests and runs Release and Rollback.

**AWS access:** GitHub's OIDC provider and a deploy role in `bootstrap` that only the repository's `staging` environment can assume. No long-lived AWS key is stored in GitHub. The deploy job writes `.env` from the environment's secrets, so the Makefile works the same way it does locally.

**One deploy at a time:** deploys queue behind each other, none is cancelled, and Terraform's state lock guards each stack. Deploy and Pause share one concurrency group with `queue: max`, so a pause waits for a running deploy (#173).

**Logs:** workflow logs are public, like the repository. Deploy and Pause write each step's output to the artifacts bucket and show only whether it passed; `make ci-logs RUN=<run ID>` lists a run's step logs there, and `make ci-logs RUN=<run ID> STEP=<attempt>/<step>` prints one (#169).

## Setting up GitHub (once)

In the repository's Settings on GitHub, after the first push of `main`:

1. **Branch rule:** under Rules, Rulesets, add a branch ruleset for `main` and `hotfix/**`, active, with no bypass list. Turn on "Require a pull request before merging" (0 approvals: GitHub doesn't let you approve your own pull request; allowed merge methods: merge commit only, #168), "Require status checks to pass" with the `Check` check, and "Block force pushes". Leave deletions allowed: GitHub never deletes the default branch, and a hotfix branch is deleted once merged.
2. **Environments:** under Environments, add `staging`, with deployment branches and tags limited to the selected branches `main` and `hotfix/**`. Add `staging-destructive` with the same branches and yourself as a required reviewer (#174). Add `production` with the same branches and the tag pattern `v*`: Release records each release there (#184).
3. **AWS access and secrets,** on the Mac: set `INCIMESH_GITHUB_REPOSITORY` in `.env` to the repository's `owner/name`, run `make bootstrap` to add the deploy role (#172), then `make github-secrets`. It copies the deploy's settings from `.env` into `staging`, with the role's ARN as `AWS_DEPLOY_ROLE_ARN` and the region as the `AWS_REGION` variable, and prints no value. If gh refuses, give its token the repository's Environments permission (read and write). Run it again after changing one of those settings in `.env`.
4. **Labels and pull requests:** run `make github-labels` to add the labels that Release checks and its notes group by (#184). Under Settings, Actions, General, Workflow permissions, turn on "Allow GitHub Actions to create and approve pull requests", so Release can open a hotfix's pull request back to `main`. Pull requests need no approval (step 1), so this lets the workflow approve nothing that matters.

## What a merge's deploy changes on staging

Every push to `main` deploys; Check has no path filter. So even a merge that changes only the docs updates a few things on staging and runs a real incident through it. Beyond that, a deploy applies whatever the commit changed in a stack.

| Part of staging | When a deploy changes it |
| :--- | :--- |
| Artifacts bucket | Every deploy: the build, under its commit, and the run's step logs, each kept 90 days (#160, #169) |
| The api Lambda's settings | Every deploy: the commit and release tag it reports, so its next request starts cold. No other function's settings change (#157) |
| Seed memory | Every deploy: replaced in S3 Vectors from `data/`, with documents removed from `data/` deleted (#195) |
| Dashboard | Every deploy: changed files uploaded, `index.html` last, and CloudFront's copies of the files outside `assets/` and of `config.json` invalidated (#171) |
| What the deploy's tests leave | Every deploy: `make check-aws` adds one `checkout` incident with its pages, a Slack message when Slack is on, a launch counted against the day's limits, a rollback of the demo service, the sources' status updates and a written-back resolution in memory. It restores the roster and deletes its temporary user. `make contract-aws` deletes what it makes |
| `demo-env` | Made again in full when Pause removed it: the demo service, its alarms, the traffic generator's role and the legacy monitor with a new API key (#150) |
| Lambda and agent code | When the build changes. The zips are reproducible, so an unchanged build updates nothing. A change to the `incimesh` package, the scenarios or `config/aws/` updates the four `web` Lambdas, the tools Lambda and the agent runtime together; a change under `incimesh/demo/` also updates the demo service, its traffic generator and the legacy monitor |
| Gateway tools | When `config/aws/sources.yaml` changes a source's tools |
| Other infrastructure | When the commit changes a stack's Terraform: roles and policies, Cedar policies, queues, rules, schedules, alarms, API routes, functions' settings. A plan that deletes or replaces data or an address in `edge` or `data` waits for an approval (#174) |
| Secrets and settings from GitHub | Slack's secrets and the OpenRouter key only when the code raises their version number; Google's client ID and secret, the email addresses and the Slack channel when their values change. See "When each secret is written" in [ARCHITECTURE.md](ARCHITECTURE.md) |
| Stored data | Never deleted or migrated by a deploy: incidents, events, settings, users and written-back memory stay. New code reads old records (#170) |
| `bootstrap` | Never: it is applied from the Mac only, and the deploy role can't change it (#172) |

## Versions and releases

- **Tags:** `vX.Y.Z`, starting at `v0.1.0`. The tag is the version; no workflow commits a version bump.
- **What gets tagged:** the commit of the last successful staging deployment, not the tip of `main`. A release names what was reviewed. GitHub records a staging deployment, with its result, for each Deploy run and each Rollback, so Release takes the newest one that succeeded, and its summary says if a newer one didn't. The commit must be on the branch Release runs on, contain the latest release, and not be released yet (#183).
- **The version:** the latest tag with the bump applied, so it never exists yet. The first release is `v0.1.0`, whatever the bump.
- **Notes:** GitHub generates them from the pull requests merged since the previous tag, grouped by label as `.github/release.yml` sets out: hotfixes, breaking changes, features, fixes, infrastructure, docs, then the rest. A pull request with labels from two groups is listed once, under the first (seen on `v0.1.1`, 2026-12-11). `make github-labels` adds the labels (#184).
- **Production job:** runs in the `production` environment and deploys nothing. It records a deployment of the tag there, marked successful, so the environment lists each release (#184). A real deployment goes in that job later.
- **The bump matches the changes:** `patch` is refused if a pull request since the previous tag carries the `feature` label, and `major` is the only choice when one carries `breaking`. The first release has no previous tag, so its bump isn't checked.
- **Preview:** `make release-plan [BUMP=patch] [BRANCH=main]` runs Release's checks from the Mac and prints what it would tag, changing nothing (#183).
- **Data changes wait for a release:** a field is removed (the contract step) only after a release that no longer writes it. So any released version can read what later code writes, which a hotfix or a rollback to a release relies on.

## Hotfixes

A hotfix fixes the latest release without shipping what `main` has gained since (#163).

**Two routes:**

| `main` since the latest release | Route | Version |
| :--- | :--- | :--- |
| Only fixes, or changes ready to ship | **Roll forward:** fix on `main` through the normal pipeline, then release | `patch`, or `minor` if a feature is in |
| Changes not ready to ship | **Hotfix branch** from the release's tag | `patch` on the release, such as `v0.3.0` → `v0.3.1` |

Rolling forward is the default; a hotfix branch is for when `main` can't be released.

**Hotfix branch steps:**

1. **Branch from the tag:** `git switch -c hotfix/v0.3.1 v0.3.0`, and push the branch. The branch rule lets this push through because the tag's commit passed Check; a commit that hasn't passed can't start a `hotfix/*` branch (checked 2026-12-10).
2. **Fix through a pull request** into `hotfix/v0.3.1`, labeled `hotfix`. Check runs as on `main`; the same branch rule applies to `hotfix/*`.
3. **Deploy:** the merge deploys the branch to staging and runs the staging tests. Staging now runs the release plus the fix, without `main`'s newer work; the run summary says so.
4. **Review staging,** then run Release on the hotfix branch with `patch`. It tags `v0.3.1` on the deployed commit, publishes notes from `v0.3.0` (the fix's pull requests), and runs the production job.
5. **Bring the fix back:** the Release workflow opens a pull request from `hotfix/v0.3.1` into `main`, labeled `hotfix`. GitHub creates a Check run for it but holds it until someone approves it. The branch rule is already met, by the branch's last push, which ran Check on the same commit. Approving the held run tests the fix merged with `main`; merging without it is fine, since the push to `main` runs Check before Deploy (#188, seen 2026-12-11). Merging it deploys `main` to staging again, now with the fix; until then, a push to `main` would put staging back on a version without it.
6. **Delete the branch** once the pull request is merged. The tag keeps the commit.

**Rules:**

- **Latest release only.** A hotfix branch starts from the latest tag; Release refuses one that starts from an older tag. There are no long-lived release lines to patch.
- **One version, one commit.** Release takes the version after the latest tag, so it never reuses a tag. It refuses a commit that is already released, and `minor` or `major` from a hotfix branch.
- **A release from `main` keeps the hotfix.** While a hotfix's pull request isn't merged, `main` doesn't contain the latest release, so Release on `main` refuses until it is merged and deployed (#183).
- **Versions stay in order.** `v0.3.1` follows `v0.3.0`; the next release from `main` is `v0.4.0` or later, and its notes start from `v0.3.1`, so the fix appears in both releases' notes.
- **Rollback during a hotfix** goes to the last good staging deployment, as always.

**No pre-release tags** (such as `v0.3.1-rc.1`): staging is where a candidate is reviewed, and its deployments are recorded by commit.

## Rollback

- **Stored builds:** each deploy's build is kept in `bootstrap`'s artifacts bucket under its commit for 90 days, so a rollback doesn't rebuild.
- **What passed:** each time a deploy's health, dashboard and contract checks pass on staging, the artifacts bucket records the commit under `staging/passed/`. A rollback records its commit again only if it had a record (#177).
- **Automatic:** a failed deploy, or failed health, dashboard or contract checks after it, redeploys the last commit that passed on staging and checks that it runs and the dashboard loads (#178, #179). The run stays failed, and its summary says which commit staging runs. A failed `check-aws` alone marks the run failed without rolling back, since it runs a real model and one failure can be chance; the summary names its incident. A failure before the deploy step changes nothing on staging, so it doesn't roll back. How long staging is down when a deploy breaks the health check hasn't been measured; shortening it, by checking health right after the `web` stack applies or by a shorter retry window, is a future item (#187).
- **By hand:** the Rollback workflow, with a tag or commit, or empty for the newest commit that passed other than the one staging runs; or `make rollback REF=<tag or commit>` from the Mac when GitHub is unavailable. Either runs that commit's own Makefile and Terraform code, in a git worktree, with its stored build, then checks that staging runs it and the dashboard loads. A rollback doesn't run the contract tests: the commit passed them when it was first deployed (#178). The workflow plans the commit first, waits for an approval in `staging-destructive` if the rollback deletes or replaces data or an address, and records a staging deployment of the commit (#180).
- **Code, not data:** events, incidents and settings written since stay. Plans that would delete data stop for approval before they apply (see below).
- **Keeping a rollback:** the next push to `main` deploys `main` again, so revert the change on `main` through a pull request. Pull requests merge with a merge commit (#168), so the revert undoes that commit: the Revert button on the merged pull request, or `git revert -m 1 <merge commit>`.

## Staying up during a deploy (staging)

A deploy updates staging in place (#161).

| Part | During a deploy |
| :--- | :--- |
| Alerts | Wait in the jobs queue (SQS) if a function is mid-update |
| Escalation and sweeper timers | Wait in EventBridge Scheduler and fire into the queue |
| Lambda functions | Lambda switches each function to the new code between requests; requests already running finish on the old code |
| Investigations | AgentCore Runtime lets a running session finish on the version it started on; the stuck-run sweeper resumes any that stop from their checkpoint (#176) |
| Dashboard | `make dashboard` uploads new files before `index.html`; the previous build's files stay for a day; `index.html` and `config.json` aren't cached, and CloudFront's copies are invalidated (#171) |
| Data and addresses | A plan that deletes or replaces a table, bucket, user pool, Cognito domain, API or distribution stops for approval in the `staging-destructive` environment |
| Old and new code side by side | Each change stays compatible with the previous deploy's data: add in one deploy, remove in a later one. Stored records ignore fields they don't know (#170), and `make compat` has the last release and the current code each finish an incident the other started (#175) |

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
7. **Both regions:** each deploy updates the primary region, then the standby in the second region, with the same build, so a failover never runs older code (#194; PLAN_PRODUCTION.md, P5).
