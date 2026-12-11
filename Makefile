# Deploy and tear down the AWS reference (docs/ARCHITECTURE.md, "Infrastructure"), run the app and the
# self-hosted Langfuse on this machine, and clean up. The AWS profile, region, email addresses and
# OpenRouter key come from .env.

env = $(shell grep '^$(1)=' .env 2>/dev/null | cut -d= -f2-)
# For secrets: read in the recipe's shell, so make echoes the lookup, not the value.
secret = "$$(grep '^$(1)=' .env | cut -d= -f2-)"
# Unset in CI, which signs in to AWS through GitHub's OIDC provider instead (#172).
PROFILE := $(call env,AWS_PROFILE)
ifneq ($(PROFILE),)
export AWS_PROFILE := $(PROFILE)
endif
REGION := $(call env,AWS_REGION)
export AWS_REGION := $(REGION)
export AWS_DEFAULT_REGION := $(REGION)

STACKS := edge data agent web demo-env
STACK ?=
TERRAFORM = terraform -chdir=infra/terraform/$(1)
# One copy of each Terraform provider for all the stacks: each stack's .terraform folder links to it
# instead of holding its own copy, which is about 730 MB for the AWS provider. Terraform uses a
# package from it only if the stack's lock file has its checksum, and never deletes an old version,
# so after a provider upgrade, delete the old version's folder. Two `terraform init` runs at once
# aren't safe with it; make runs the stacks one at a time (checked 2026-12-08).
export TF_PLUGIN_CACHE_DIR := $(CURDIR)/infra/terraform/.plugin-cache
# The lock files hold the providers' checksums for this Mac and for GitHub's Linux runners. After a
# provider upgrade, record both in each stack with
#   terraform providers lock -platform=darwin_arm64 -platform=linux_amd64
# In CI, `terraform init` checks the providers against the lock files but never changes them: a
# changed file would mark the deployed commit "-dirty" partway through a run.
LOCKFILE := $(if $(CI),-lockfile=readonly)
ACCOUNT = $(shell aws sts get-caller-identity --query Account --output text)
STATE_BUCKET = incimesh-tfstate-$(ACCOUNT)-$(REGION)
# Each deploy's build, for 90 days, and the deploy workflows' logs (#160, #169).
ARTIFACTS_BUCKET = incimesh-artifacts-$(ACCOUNT)-$(REGION)
# The repository whose `staging` environment may deploy (#166, #172). Empty: no deploy role.
REPOSITORY := $(call env,INCIMESH_GITHUB_REPOSITORY)
# What the API's health endpoint reports (#157): the commit, marked if files differ from it, and
# its release tag, if it has one.
COMMIT := $(shell git rev-parse HEAD 2>/dev/null)$(shell git diff --quiet HEAD -- 2>/dev/null || echo -dirty)
RELEASE := $(shell git describe --exact-match --tags --match 'v*' HEAD 2>/dev/null)
# The stacks that read a stack's outputs, so it can't go while they exist.
DEPENDENTS_edge := web demo-env
DEPENDENTS_data := agent web demo-env
DEPENDENTS_agent := web demo-env
DEPENDENTS_web := demo-env
DEPENDENTS_demo-env :=

# Not the up-, down- and init- pattern targets: make skips pattern rules for phony targets.
.PHONY: up down deploy pause nuke package deploy-agent seed-memory check-aws check-paused contract-aws \
	tf-check plan-check dashboard check-staging store-build fetch-build ci-logs store-logs compat github-secrets \
	rollback rollback-target record-passed github-labels release-plan \
	clean local bootstrap langfuse-env langfuse-up langfuse-down langfuse-nuke check-langfuse

ifeq ($(STACK),)
up: bootstrap deploy
down: down-demo-env down-web down-agent
else
up: up-$(STACK)
down: down-$(STACK)
endif

# Terraform doesn't make the cache's folder itself.
$(TF_PLUGIN_CACHE_DIR):
	mkdir -p $@

# Applied from this machine only; no workflow touches it (#172). The deploy role trusts GitHub's
# subject for the repository's `staging` environment, which names the owner and the repository with
# their IDs, as GitHub gives it (checked 2026-12-08).
bootstrap: | $(TF_PLUGIN_CACHE_DIR)
	$(call TERRAFORM,bootstrap) init -input=false
	@subject=""; \
	if [ -n "$(REPOSITORY)" ]; then \
		subject=$$(gh api "repos/$(REPOSITORY)/actions/oidc/customization/sub" \
			--jq 'if .use_default then (.sub_claim_prefix // "repo:$(REPOSITORY)") else "" end') \
			|| { echo "Couldn't read GitHub's OIDC subject for $(REPOSITORY). Is gh signed in?"; exit 1; }; \
		test -n "$$subject" \
			|| { echo "$(REPOSITORY) has a custom OIDC subject, which the deploy role can't trust."; exit 1; }; \
	fi; \
	TF_VAR_github_subject="$$subject" TF_VAR_budget_email=$(call secret,INCIMESH_BUDGET_EMAIL) \
		$(call TERRAFORM,bootstrap) apply -input=false -auto-approve -var region=$(REGION)

init-%: | $(TF_PLUGIN_CACHE_DIR)
	$(call TERRAFORM,$*) init -input=false -reconfigure $(LOCKFILE) \
		-backend-config="bucket=$(STATE_BUCKET)" -backend-config="key=$*.tfstate" \
		-backend-config="region=$(REGION)" -backend-config="use_lockfile=true"

# Each stack gets only the variables it declares. Slack on AWS is on when .env holds the AWS
# Slack app's bot token (#132).
VARS_data = TF_VAR_ops_email=$(call secret,INCIMESH_BUDGET_EMAIL) \
	TF_VAR_sender_email=$(call secret,INCIMESH_SENDER_EMAIL) \
	TF_VAR_slack=$$(grep -q '^SLACK_AWS_BOT_TOKEN=.' .env && echo true || echo false) \
	TF_VAR_slack_bot_token=$(call secret,SLACK_AWS_BOT_TOKEN) \
	TF_VAR_slack_signing_secret=$(call secret,SLACK_AWS_SIGNING_SECRET) \
	TF_VAR_google_client_id=$(call secret,GOOGLE_CLIENT_ID) \
	TF_VAR_google_client_secret=$(call secret,GOOGLE_CLIENT_SECRET)
VARS_agent = TF_VAR_openrouter_api_key=$(call secret,OPENROUTER_API_KEY) TF_VAR_state_bucket=$(STATE_BUCKET) \
	TF_VAR_slack_channel=$(call env,INCIMESH_SLACK_CHANNEL)
VARS_web = TF_VAR_state_bucket=$(STATE_BUCKET) TF_VAR_commit=$(COMMIT) TF_VAR_release=$(RELEASE)
VARS_demo-env = TF_VAR_state_bucket=$(STATE_BUCKET)

# The five stacks and the dashboard, without bootstrap: what the Deploy workflow runs (#172).
deploy: $(addprefix up-,$(STACKS)) dashboard

# Each stack applies the plan it showed. Apply gets the stack's variables again for the ephemeral
# ones, such as the Slack secrets, which a saved plan doesn't keep. The stacks holding data or an
# address are checked first (#161, #174): a plan that deletes or replaces a table, bucket, vector
# store, user pool, Cognito domain, API or distribution stops here, unless ALLOW_DESTRUCTIVE=1.
GUARDED := edge data
PLAN = .terraform/deploy.tfplan
PLAN_CHECK = $(call TERRAFORM,$(1)) show -json $(PLAN) | uv run python -m incimesh.deploy.plan_check $(1)

up-%: init-%
	@test "$*" = data || (test -f dist/lambda.zip && test -f dist/agent.zip && test -f dist/demo.zip \
		&& test -f dist/gateway.json && test -f dashboard/dist/index.html) || $(MAKE) package
	$(VARS_$*) $(call TERRAFORM,$*) plan -input=false -var region=$(REGION) -out=$(PLAN)
	@if [ -n "$(filter $*,$(GUARDED))" ] && [ "$(ALLOW_DESTRUCTIVE)" != 1 ]; then $(call PLAN_CHECK,$*); fi
	$(VARS_$*) $(call TERRAFORM,$*) apply -input=false $(PLAN)

# The guarded stacks' plans, applying nothing: the Deploy workflow runs it to ask for an approval
# before it deploys (#174). With DESTRUCTIVE_FILE set, a destructive plan adds its stack's name to
# that file instead of failing.
plan-check: $(addprefix plan-check-,$(GUARDED))

plan-check-%: init-%
	$(VARS_$*) $(call TERRAFORM,$*) plan -input=false -var region=$(REGION) -out=$(PLAN)
	@$(call PLAN_CHECK,$*); status=$$?; \
	if [ $$status = 2 ] && [ -n "$(DESTRUCTIVE_FILE)" ]; then echo $* >> "$(DESTRUCTIVE_FILE)"; \
	elif [ $$status != 0 ]; then exit $$status; fi

# The dashboard's build, after the stacks: new files first, index.html last, and the replaced
# build's files kept for a day (#161, #171).
dashboard: init-edge
	uv run python -m incimesh.deploy.dashboard $$($(call TERRAFORM,edge) output -raw dashboard_bucket) \
		$$($(call TERRAFORM,edge) output -raw dashboard_distribution_id) dashboard/dist

# Destroying reads only the state, without a refresh: a refresh evaluates each resource's
# arguments, the packages' checksums among them, so a checkout without a build, such as the Pause
# workflow's, couldn't destroy.
down-%: init-%
	@for dependent in $(DEPENDENTS_$*); do \
		$(MAKE) --no-print-directory init-$$dependent >/dev/null; \
		if [ -n "$$($(call TERRAFORM,$$dependent) state list)" ]; then \
			echo "$* is still used by $$dependent: make down STACK=$$dependent first"; exit 1; \
		fi; \
	done
	$(VARS_$*) $(call TERRAFORM,$*) destroy -input=false -auto-approve -refresh=false -var region=$(REGION)

# Stop what bills by the hour (#143): the traffic generator's schedule, which the API makes in the
# agent stack's group, then the demo-env stack. Data, the API and the dashboard stay up, and launches
# answer 503 until `make up STACK=demo-env`.
pause: init-agent
	@group=$$($(call TERRAFORM,agent) output -json environment 2>/dev/null \
		| jq -r '.INCIMESH_AWS_SCHEDULE_GROUP // empty'); \
	if [ -n "$$group" ]; then \
		for name in $$(aws scheduler list-schedules --group-name "$$group" --name-prefix traffic- \
			--query 'Schedules[].Name' --output text); do \
			aws scheduler delete-schedule --group-name "$$group" --name "$$name" && echo "Stopped $$name"; \
		done; \
	fi
	$(MAKE) --no-print-directory down-demo-env

# Everything, data, the front door and Terraform state included, and the budget alarm with them,
# after typing the account's ID. For a full teardown; `make down` keeps the data and edge stacks,
# and the API's and the dashboard's addresses with edge (#152).
nuke: | $(TF_PLUGIN_CACHE_DIR)
	@printf 'This destroys every stack, the data, the Terraform state and the budget alarm.\n'; \
	printf 'Type the AWS account ID to go on: '; read answer; \
	if [ "$$answer" != "$(ACCOUNT)" ]; then echo "That isn't this account's ID. Nothing was destroyed."; exit 1; fi
	$(MAKE) --no-print-directory down
	$(MAKE) --no-print-directory down-data
	$(MAKE) --no-print-directory down-edge
	$(call TERRAFORM,bootstrap) init -input=false
	TF_VAR_budget_email=$(call secret,INCIMESH_BUDGET_EMAIL) \
		$(call TERRAFORM,bootstrap) destroy -input=false -auto-approve -var region=$(REGION)

package:
	./infra/package.sh

deploy-agent: package up-agent

# Build output, test reports and caches, all gitignored, which the next build, check or test run
# makes again; `make up` builds the zips first when they're missing. Keeps .env, the local state in
# .incimesh/, the installed packages and everything in infra/terraform/, where bootstrap keeps its
# state and Terraform its provider cache.
clean:
	rm -rf dist dashboard/dist dashboard/coverage coverage htmlcov playwright-report test-results \
		.coverage .pytest_cache .ruff_cache .import_linter_cache .mypy_cache .terraform-check .playwright-mcp
	find . \( -name .git -o -name .venv -o -name node_modules \) -prune -o \
		-type d -name __pycache__ -prune -exec rm -rf {} +

# The app on this machine, served the way the end-to-end tests serve it: the built dashboard and the
# API on one server, at http://localhost:8000, with the settings in .env and the local state in
# .incimesh/. Settings given on the command line win over .env's: `INCIMESH_MODEL=scripted make local`.
local:
	npm run build -w dashboard
	uv run --env-file .env uvicorn --factory incimesh.app.main:app --port 8000

# The AWS profile's settings, as the agent stack gives them, for commands run from here.
AWS_ENV = eval "$$($(call TERRAFORM,agent) output -json environment \
	| jq -r 'to_entries[] | "export \(.key)=\(.value | @sh)"')"

seed-memory: init-agent
	$(AWS_ENV) && uv run --env-file .env incimesh seed-memory

check-aws: init-data init-web
	INCIMESH_API_URL=$$($(call TERRAFORM,web) output -raw api_url) \
	INCIMESH_USER_POOL_ID=$$($(call TERRAFORM,data) output -raw user_pool_id) \
	INCIMESH_CLIENT_ID=$$($(call TERRAFORM,data) output -raw client_id) \
		uv run python infra/check_aws.py

# Terraform's format and validate checks for every stack, with no backend and no AWS access, as the
# Check workflow runs them (#157). Each stack initializes in .terraform-check/<stack>, so the stacks'
# real backends here are left alone; the providers come from the shared cache. CI installs the
# version in .terraform-version.
TF_CHECK = $(CURDIR)/.terraform-check

tf-check: | $(TF_PLUGIN_CACHE_DIR)
	@want=$$(cat .terraform-version); have=$$(terraform version -json | jq -r .terraform_version); \
	if [ "$$want" != "$$have" ]; then \
		echo "Warning: Terraform $$have here, but .terraform-version says $$want."; \
	fi
	terraform -chdir=infra/terraform fmt -check -recursive
	@set -e; for stack in bootstrap $(STACKS); do \
		export TF_DATA_DIR=$(TF_CHECK)/$$stack; \
		$(call TERRAFORM,$$stack) init -backend=false -input=false -no-color $(LOCKFILE) >/dev/null; \
		printf '%s: ' $$stack; $(call TERRAFORM,$$stack) validate -no-color; \
	done

check-paused:
	uv run python infra/check_paused.py

# After a deploy: the API reports this commit, directly and through the public link, and the
# dashboard loads with its scripts (#157).
check-staging: init-web
	uv run python -m incimesh.deploy.check_staging $$($(call TERRAFORM,web) output -raw api_url) \
		$$($(call TERRAFORM,web) output -raw dashboard_url) $(COMMIT)

# Each deploy's build in the artifacts bucket under its commit, for 90 days, so a rollback reuses
# it without building again (#160).
BUILD_FILES = dist/lambda.zip dist/agent.zip dist/demo.zip dist/gateway.json dashboard/dist
store-build:
	tar -czf - $(BUILD_FILES) | aws s3 cp - s3://$(ARTIFACTS_BUCKET)/builds/$(COMMIT).tar.gz

fetch-build:
	aws s3 cp s3://$(ARTIFACTS_BUCKET)/builds/$(COMMIT).tar.gz - | tar -xzf -

# Rollback (#160). After the health, dashboard and contract checks pass on staging, the Deploy
# workflow records the commit; a rollback returns to the newest commit recorded.
record-passed:
	uv run python -m incimesh.deploy.rollback record $(ARTIFACTS_BUCKET) $(COMMIT)

# The commit a rollback redeploys: REF, a tag or commit, or else the newest that passed on staging
# other than FAILED or, without it, other than the one staging runs now. Its build must be stored.
# With TARGET_FILE, `rollback-target` writes it there instead of printing it.
ROLLBACK_TARGET = uv run python -m incimesh.deploy.rollback target $(ARTIFACTS_BUCKET) \
	"$$($(call TERRAFORM,web) output -raw api_url)" "$(REF)" $(if $(FAILED),--failed $(FAILED))

rollback-target: init-web
	$(ROLLBACK_TARGET) > $(or $(TARGET_FILE),/dev/stdout)

# Redeploys that commit with its own Makefile, Terraform code and stored build, from a git worktree,
# then checks that staging runs it and the dashboard loads (#178): the commit passed the contract
# tests when it was first deployed. Then it records the commit again, if it had passed before. The data stays: a plan that would delete or replace data stops,
# as in a deploy, unless ALLOW_DESTRUCTIVE=1 (#161, #174). Works from this machine with no GitHub,
# given the commit here.
ROLLBACK_TARGETS := deploy seed-memory check-staging
rollback: init-web
	@commit=$$($(ROLLBACK_TARGET)) || exit 1; \
	echo "Rolling staging back to $$commit."; \
	ARTIFACTS_BUCKET=$(ARTIFACTS_BUCKET) ./infra/rollback.sh $$commit $(ROLLBACK_TARGETS) \
		&& uv run python -m incimesh.deploy.rollback record $(ARTIFACTS_BUCKET) $$commit --again \
		&& echo "Staging runs $$commit again. The next push to main deploys main again: to keep this," \
		&& echo "revert the change on main through a pull request (git revert -m 1 <merge commit>)."

# A deploy run's logs, which the workflows keep in the artifacts bucket, since the repository's
# workflow logs are public (#169). RUN is the run's ID; without STEP, it lists them.
ci-logs:
	@test -n "$(RUN)" || { echo "Usage: make ci-logs RUN=<run ID> [STEP=<attempt>/<step>]"; exit 2; }
	@if [ -n "$(STEP)" ]; then aws s3 cp s3://$(ARTIFACTS_BUCKET)/logs/$(RUN)/$(STEP).log -; \
	else aws s3 ls --recursive s3://$(ARTIFACTS_BUCKET)/logs/$(RUN)/; fi

# In a workflow: copy its job's step logs, which infra/ci/quiet.sh wrote, to the artifacts bucket.
store-logs:
	@test -n "$(GITHUB_RUN_ID)" || { echo "store-logs runs in a GitHub workflow."; exit 2; }
	@if [ -d "$(RUNNER_TEMP)/logs" ]; then aws s3 cp --recursive --only-show-errors "$(RUNNER_TEMP)/logs" \
		s3://$(ARTIFACTS_BUCKET)/logs/$(GITHUB_RUN_ID)/$(GITHUB_RUN_ATTEMPT)/ && echo "Logs kept: make ci-logs RUN=$(GITHUB_RUN_ID)"; \
	else echo "No logs to keep."; fi

# The last release and this code each write what the other reads and finishes (#161, #175).
compat:
	./infra/compat.sh

# The deploy's settings from .env into the repository's `staging` environment on GitHub, without
# printing a value (#172).
github-secrets:
	./infra/github_secrets.sh

# The pull request labels that Release checks and its notes group by (#158, #163). Safe to run again.
github-labels:
	./infra/github_labels.sh

# What the Release workflow would do (#183), changing nothing: the commit, the version and the pull
# requests since the last release. BUMP is patch, minor or major; BRANCH is main or a hotfix branch.
BUMP ?= patch
BRANCH ?= main
release-plan:
	git fetch --quiet --tags origin $(BRANCH)
	uv run python -m incimesh.deploy.release plan $(BUMP) $(BRANCH) --ref origin/$(BRANCH)

# The contract suites against AWS, on 4 workers (#181). Each test makes its own resources, and each
# worker deletes what its tests made.
contract-aws:
	INCIMESH_CONTRACT_AWS=1 uv run pytest tests/contract --no-cov -q -n 4

# Self-hosted Langfuse on this machine (#155), on Colima's Docker. Its settings come from .env,
# where `langfuse-env` adds any that are missing. `langfuse-down` keeps the data;
# `langfuse-nuke` deletes it.
LANGFUSE = docker compose --env-file .env -f infra/langfuse/docker-compose.yml

langfuse-env:
	@./infra/langfuse/env.sh

langfuse-up: langfuse-env
	$(LANGFUSE) up -d --wait --wait-timeout 600
	@echo "Langfuse is up at http://localhost:3100. Sign in as admin@example.com with the password" \
		"in .env's LANGFUSE_LOCAL_USER_PASSWORD."

langfuse-down:
	$(LANGFUSE) down

langfuse-nuke:
	@printf 'This deletes every trace, dataset and experiment in the self-hosted Langfuse.\n'; \
	printf 'Type nuke to go on: '; read answer; \
	if [ "$$answer" != nuke ]; then echo "Nothing was deleted."; exit 1; fi
	$(LANGFUSE) down --volumes

# Scripted model only, so it calls no model (#155).
check-langfuse:
	uv run --env-file .env python infra/check_langfuse.py
