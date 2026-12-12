# Plan: production

Productionization: what it takes to run IncidentMesh for others, beyond its features. [PLAN.md](PLAN.md) holds the build of the product's features; this plan follows the same process (see [PROCESS.md](PROCESS.md)) and doesn't depend on PLAN.md's phase 7, so either can go first.

| Phase | Area | State |
| :--- | :--- | :--- |
| P1 | CI/CD | Done (#189, #196) |
| P2 | Jira integration | Future item (#186) |
| P3 | Observability | Scoped; future item (#190) |
| P4 | Security and secrets | Scoped; future item (#190) |
| P5 | Data governance and safety | Scoped; future item (#190) |
| — | Production readiness review | Placeholder; future item (#190) |

P2 to P5 and the readiness review are future items, revisited later (#186, #190). P3 to P5 list only what PLAN.md's phases 0 to 7 and P1 leave to do; their tasks and success criteria are written when they're taken up.

## Phase P1: CI/CD

Every change reaches AWS through one pipeline: local development and tests, a pull request that builds and tests, a merge to `main` that deploys to staging and tests it there, and an optional release (#156 to #163). [CICD.md](CICD.md) describes the environments, the pipeline, versions, rollback, hotfixes, staying up during a deploy, and what production would need. Evals stay out of every workflow. The repository is public (#166); agents push feature and `hotfix/*` branches and open pull requests, and the user merges them (#167).

### P1a: Check on pull requests (#157)

- [x] The Check workflow runs on pull requests to `main` and on pushes to `main`, no longer on every push to any branch.
- [x] It adds `terraform fmt -check` and `terraform validate` for every stack, without a backend or AWS credentials, also as `make tf-check`, with Terraform pinned to the version used locally.
- [x] It builds the packages (`make package` and the dashboard build), so a pull request that breaks the build fails.
- [x] Workflow actions are pinned to a commit, and each job's `permissions` allow only what it uses.
- [x] `docs/README.md` lists the repository settings the user makes once: a branch rule on `main` that requires a pull request and a green Check, the `staging`, `staging-destructive` and `production` environments, and the staging secrets.

### P1b: Deploy to staging on push to `main` (#157)

- [x] `bootstrap` adds GitHub's OIDC provider and a deploy role that only the repository's `staging` environment can assume. The repository's name comes from `.env` (`INCIMESH_GITHUB_REPOSITORY`), not from a committed file. No long-lived AWS keys go to GitHub.
- [x] The Deploy workflow runs on pushes to `main` after Check passes, one at a time (a later push waits; none is cancelled), in the `staging` environment:
  - [x] Build once: the packages and the dashboard, kept as the run's artifact.
  - [x] Write `.env` from the environment's secrets inside the job, so the Makefile reads it as it does locally. No secret is printed.
  - [x] `make up` with the built packages. It brings back a paused (`demo-env` missing) or downed (`agent`, `web` and `demo-env` missing) environment, and deploys over a running one.
  - [x] `make seed-memory`.
  - [x] Test staging: the health endpoint reports the deployed commit, the dashboard loads from the public link, `make contract-aws` passes, and `make check-aws` runs one scenario end to end. `check-aws` calls the deployed model, a few cents per deploy (#157).
- [x] The API's health endpoint and the dashboard's health page show the deployed commit and, once one exists, the release tag it carries.
- [x] A Pause workflow runs `make pause`, by hand and every night at 02:17 Pacific, so a forgotten staging doesn't bill overnight (#159, #182). The next deploy brings it back. Closed as by hand only (#196): it passed by hand on 2026-12-10, and GitHub never started its schedule.
- [x] Staging keeps its names, state keys, the public link, the API's address and the Cognito domain, so the Slack and Google settings don't change (#152, #153, #156).
- [x] Each deploy's build is kept in the `bootstrap` stack's artifacts bucket under its commit, for 90 days, so a rollback reuses it without rebuilding (#160).

**Staying up during a deploy (#161; see CICD.md):** a deploy over a running staging updates it in place and never takes a stack down.

- [x] The Deploy workflow only runs `terraform apply`; no workflow path runs `make down` or destroys a stack, except Pause, which only removes `demo-env`.
- [x] Before applying, the workflow reads each stack's plan. If a change would delete or replace a resource that holds data or an address (the `data` and `edge` stacks' tables, buckets, user pool, Cognito domain, API and distribution), it stops and waits for an approval in the `staging-destructive` environment.
- [x] The dashboard's new files upload before `index.html`, and the previous build's hashed files stay for a day, so a page open during a deploy keeps loading its scripts. `index.html` and `config.json` are served with no caching, and the deploy invalidates them in CloudFront.
- [x] Changes are backward compatible across one deploy: a new version reads events, checkpoints and settings the previous one wrote, and the previous one ignores what it doesn't know (#170). `make compat`, which Check runs, has the last release and the current code each finish an incident the other started (#175). Removing a field takes two deploys (expand, then contract).
- [x] An investigation that is running when the agent is updated finishes: AgentCore Runtime lets the session finish on the version it started on, and the stuck-run sweeper resumes any that stop from their checkpoint (#176, checked 2026-12-08). Closed without its own run (#189).
- [x] Intake, paging and escalation keep working through a deploy: alerts queue in SQS and timers in EventBridge Scheduler, and Lambda swaps each function's code between requests. Closed without its own run (#189).

### P1c: Rollback (#160; see CICD.md)

- [x] **Automatic:** if the deploy fails, or the health, dashboard or contract checks fail afterward, the Deploy workflow redeploys the last commit that passed on staging, from its stored build, and checks that staging runs it and the dashboard loads (#178). The run is marked failed, and the rollback is noted in its summary. A failed `check-aws` alone marks the run failed without rolling back, since one model run can fail by chance; the summary names the incident to look at, by ID and dashboard path, since it is public.
- [x] **By hand:** a Rollback workflow takes a release tag or commit, by default the previous successful staging deployment, and redeploys it the same way. It uses that commit's Terraform code with its stored build, checks that staging runs it and the dashboard loads, and records a staging deployment for that commit.
- [x] A rollback restores code and infrastructure, not data: events, incidents and settings written since stay. Deploys that would delete data already stop for approval (#161).
- [x] The next push to `main` deploys `main` again. To keep a rollback, revert the change on `main` through a pull request; the Rollback workflow's summary says so.
- [x] `make rollback REF=<tag or commit>` does the same from the Mac, for when GitHub is unavailable.

### P1d: Releases (#158)

- [x] `.github/release.yml` groups the generated notes by pull request label: features, fixes, infrastructure, docs, other.
- [x] A Release workflow, run by hand with a bump (`patch`, `minor` or `major`):
  - [x] Finds the commit of the last successful staging deployment, and stops if there is none.
  - [x] Works out the next version from the latest `vX.Y.Z` tag, starting at `v0.1.0`, the version in `pyproject.toml`.
  - [x] Tags that commit and publishes a GitHub release whose notes list the pull requests merged since the previous tag.
  - [x] Runs a production job in the `production` environment that records the release and deploys nothing.
- [x] The tag is the version; no workflow commits a version bump.
- [x] Release refuses `patch` when a pull request since the previous tag has the `feature` label, anything but `major` when one has `breaking`, and a tag that already exists.

**Hotfixes (#163; see CICD.md):**

- [x] Deploy also runs on pushes to `hotfix/*` branches, in the same queue as `main`, and the run summary says staging is on a hotfix branch.
- [x] Release run on a `hotfix/*` branch allows only `patch`, bumps the version of the tag the branch started from, writes notes from that tag, and opens a pull request from the branch into `main`.
- [x] The README's one-time settings apply the `main` branch rule to `hotfix/*` too, and add the `hotfix` label, which `.github/release.yml` groups first.

**Success criteria:**

- [x] A pull request with a failing test shows a red Check and can't be merged; fixed, it turns green and merges. Checked with `gh`.
- [x] A push to `main` with staging paused deploys and passes its tests, and the health endpoint reports that push's commit. Checked with `gh` and `curl`.
- [x] A push to `main` with staging running deploys over it, with the same public link and API address as before. During the deploy, a probe polling the health endpoint and the dashboard every 2 seconds sees no error, and an alert sent to the intake webhook opens an incident. Closed without the alert (#189): probes through three deploys got only 200s, at the same addresses; the alert, which pages through Slack, wasn't sent.
- [x] An investigation started just before a deploy that changes the agent finishes after it, with its proposal approved and the incident closed. Closed without its own run (#189): it pages through Slack.
- [x] A change that would replace the `data` stack's events table stops the Deploy workflow at the approval, and nothing is applied.
- [x] A push whose build breaks the health check on staging rolls back automatically: the health endpoint then reports the previous commit, and its checks pass. Closed without its own run (#187): the same step rolled staging back on GitHub after a failed contract test.
- [x] The Rollback workflow, given the previous release tag, redeploys it from the stored build without rebuilding, and the health endpoint reports that tag's commit. The next push to `main` deploys `main` again. Closed without a tag run (#187): the workflow ran on GitHub with its default, and tests cover resolving a tag.
- [x] `make compat` fails on a change that stops writing a field the previous release requires (#175). Closed without its own run (#189): it has passed against `v0.1.0` both ways, but hasn't been seen to fail.
- [x] Two pushes in a row deploy one after the other, the second after the first finishes.
- [x] The Pause workflow leaves nothing that bills by the hour, checked with `make check-paused`.
- [x] A hotfix from `v0.1.0`, with an unreleased feature already on `main`: the hotfix branch deploys to staging without the feature, Release creates `v0.1.1` with only the fix's pull request in its notes, and the pull request back to `main` is opened; once merged, staging runs `main` with the fix. Checked with `gh` and the health endpoint.
- [x] Release refuses `patch` on `main` while it holds a pull request labeled `feature`, and `minor` on a hotfix branch.
- [x] The Release workflow with `patch` creates `v0.1.0` on the commit staging runs, with release notes listing the pull requests merged since the start, and a production deployment that changed nothing on AWS. Checked with `gh release view` and the AWS CLI.
- [x] No workflow runs the evals, and no workflow log prints a secret, checked by searching the logs for each secret's value.

## Phase P2: Jira integration (future)

A future item, not planned: only the user would see the issues it makes (#186). If it's taken up, Jira is a new integration, so it needs a recorded decision and an update to OVERVIEW.md's scope first. Questions to settle then:

- **What syncs:** a Jira issue per incident, with the diagnosis, approvals and actions as comments, and the issue closed when the incident closes; or more, such as follow-up tasks from the review.
- **Direction:** IncidentMesh to Jira only, or Jira's changes back to IncidentMesh through webhooks.
- **Shape:** an outbound adapter behind the outbox, like `AlertAction` delivery, so paging never waits for Jira.
- **Account:** Jira Cloud's free plan, a local fake for tests and the local run, and the credentials in `.env` and the staging secrets.

## Phase P3: Observability (scoped, future)

**Already in place:** CloudWatch logs for every function with 14-day retention (#148, #149); the API's access log; AgentCore Observability traces on AWS; the dead-letter-queue alarm emailing the operator (#145); the health endpoint and page; the event log, which records every decision, approval and action; the AWS budget alarm; and, after phase 7, Langfuse traces locally. P1 adds deploy probes and the deployed commit on the health page.

**Still to do:**

- **Service-level objectives** for time to page and time to proposal, measured continuously and not only during deploys, with alarms when they slip (see CICD.md, "Production: latency during deploys").
- **One incident across every log:** the incident and investigation IDs in structured logs of the intake, jobs, API and agent, so one query follows an incident end to end.
- **Metrics on the agent's work:** investigations started, finished, failed and resumed; time per step; tokens and model cost per incident; approvals and rejections.
- **Alarms on the API and the agent:** errors and latency on the API, failed or stuck investigations, the model provider's errors and rate limits.
- **Who watches IncidentMesh:** when IncidentMesh itself fails, something outside it must page a person; it can't page about itself.
- **A synthetic alert on a schedule,** not only in deploys, to show the path from alert to page works.
- **Dashboards** for the above, and a decision on log retention beyond 14 days.

## Phase P4: Security and secrets (scoped, future)

**Already in place:** `.env` kept out of git; SSM Parameter Store for Slack's secrets and the intake token; AgentCore Identity for the OpenRouter key, read with each workload's own identity (#120, #123); Cognito sign-in through the generic OIDC check, with the roster deciding who acts (#119); Slack request signatures checked; each function's role limited to its own log group (#149); the approval gate and its invariants (AGENTS.md); AgentCore Policy as a second guardrail (#139); the adversarial scenarios A1 to A8. P1 adds the OIDC deploy role and keeps AWS keys out of GitHub. ARCHITECTURE.md's "Secrets, roles and connections" draws where each secret is kept, which role reads it, and how each connection is secured.

**Still to do:**

- **Rotating secrets:** a way and a schedule to rotate the OpenRouter key, Slack's secrets, Google's client secret and the intake token, without downtime.
- **Least privilege for the deploy role,** narrowed to the project's resources.
- **Supply chain:** dependency and vulnerability scanning for Python, npm and Terraform providers; GitHub's secret scanning with push protection; code scanning.
- **Edge protection:** rate limits on the API and the intake webhook, and a web application firewall in front of CloudFront and API Gateway.
- **The dashboard's headers:** a content security policy and the other security headers.
- **Audit trail of the account:** CloudTrail, and who may change the `admin` group and the roster.
- **A threat model** written down, including prompt injection beyond A1 to A8 and what a stolen session or token can do.

## Phase P5: Data governance and safety (scoped, future)

**Already in place:** the event log records every decision, approval, action and result; deletion protection on the tables and the user pool when data is retained; versioning on the Terraform state bucket; adversarial content kept out of seed memory; large tool outputs in the blob store, not in graph state; traces kept on the Mac with the self-hosted Langfuse (#155). P1 stops deploys that would delete data (#161).

**Still to do:**

- **What reaches the model provider:** logs, alerts and memory can hold personal or secret data. Decide what to redact before a model sees it, and record the provider's data-retention terms, dated.
- **Retention and deletion:** how long events, incidents, checkpoints, blobs, memory and user accounts are kept, and how a person's data is deleted on request.
- **Backups and restore:** point-in-time recovery for the tables, versioning for the buckets, and a restore drill with a measured time.
- **Data in a second region (production only, #193):** replicate the tables, the buckets and the memory index to a second region, so losing production's region doesn't lose incidents, approvals or memory. Set a target for how much recent data a region loss may lose; the failover drill below measures it. Staging stays in one region. Replication doesn't replace the backups above: it copies bad writes and deletions too.
- **Failover to the second region (production only, #194):** a standby of every stack in the second region, on the replicated data, that takes over without waiting for a person when production's region fails, so paging goes on. Set a target for how long a region loss may stop paging. The work:
  - **Routing:** production's own domain in Route 53, with failover records and health checks on the health endpoint, for intake, the API, Slack's requests and the dashboard.
  - **Taking over:** how the standby learns it is active. It then turns on outbox delivery, rebuilds pending escalation timers from the event log and resumes stuck runs from their checkpoints.
  - **Sign-in:** a second user pool with the same sign-in methods and groups, and its redirect address in Google's client.
  - **Secrets:** Slack's secrets, the intake token and the model provider's key in both regions, and rotated in both (P4).
  - **Approvals:** honored only in the region that granted them; a proposal approved before a failover is approved again after it.
  - **Deploys:** each production deploy updates both regions with the same build (CICD.md).
  - **Failing back:** by hand, once the primary is healthy and replication has caught up.
  - **Drill:** with the primary's functions and agent stopped while alerts arrive, the standby pages within the target, an escalation timer fires, a stuck investigation resumes, an approval granted before the failover is refused and a new one runs the action once. Failing back then loses nothing.
- **An audit log that can't be edited:** the event log is append-only by convention; decide whether it must be enforced, for example with S3 Object Lock on an exported copy.
- **Memory safety:** who reviews what an incident writes back into memory, since memory steers later diagnoses, and how a bad entry is found and removed.
- **Where data lives:** the regions, production's second one included, and which data leaves them (the model provider, Slack, Google, and Jira if P2 is built).

## Production readiness (placeholder, future)

A go/no-go review before anything runs as production. To write when P3 to P5 are taken up (#190): each item links to the phase criterion that proves it, plus the checks no single phase owns. Not a task list until then. Items to cover at least:

- **On call for IncidentMesh itself:** who is paged when it fails, and its own runbooks.
- **Restore tested:** a restore drill done, with the time it took.
- **Region loss:** a failover drill done, with how long paging stopped and the data lost, and a failback that lost nothing.
- **Load:** behavior at the expected alert volume and during an alert storm.
- **Cost:** the monthly cost at production volume, models included.
- **Provider terms:** the data terms of each provider that receives data, recorded and dated.
- **Staying up, seen end to end:** an alert sent to intake during a deploy opens an incident, an investigation started just before an agent update finishes after it, and `make compat` fails on a change that breaks the last release. P1 closed these without their own runs (#189).
- **Every phase's criteria met:** P1 and P3 to P5 ticked off.

## Risks

| Risk | Mitigation |
| :--- | :--- |
| The staging deploy role can do what Terraform does, IAM included. | Only jobs in the repository's `staging` environment can assume it, which only `main` and `hotfix/*` may use, after a push that passed Check. It can't change itself, GitHub's provider or the bootstrap buckets, or make long-lived credentials (#172). Narrowing it to the project's resource names, and a permissions boundary on the roles it makes, are left to P4. |
| A deploy fails halfway and leaves staging mixed. | Deploys run one at a time, Terraform state is locked, a failed deploy rolls back to the last good build (#160), and a rerun converges. |
| A bad change deletes data that a rollback can't bring back. | Plans that delete or replace stateful resources stop for approval (#161, #174). The tables and the user pool have deletion protection only with `retain_data`, which staging leaves off, so on staging the approval is the guard (checked 2026-12-10). |

## Open decisions

- P2 to P5's tasks and success criteria, when they're taken up (#190).
