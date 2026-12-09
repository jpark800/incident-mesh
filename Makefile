# Deploy and tear down the AWS reference (docs/ARCHITECTURE.md, "Infrastructure"), run the app and the
# self-hosted Langfuse on this machine, and clean up. The AWS profile, region, email addresses and
# OpenRouter key come from .env.

env = $(shell grep '^$(1)=' .env 2>/dev/null | cut -d= -f2-)
# For secrets: read in the recipe's shell, so make echoes the lookup, not the value.
secret = "$$(grep '^$(1)=' .env | cut -d= -f2-)"
export AWS_PROFILE := $(call env,AWS_PROFILE)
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
ACCOUNT = $(shell aws sts get-caller-identity --query Account --output text)
STATE_BUCKET = incimesh-tfstate-$(ACCOUNT)-$(REGION)
# The stacks that read a stack's outputs, so it can't go while they exist.
DEPENDENTS_edge := web demo-env
DEPENDENTS_data := agent web demo-env
DEPENDENTS_agent := web demo-env
DEPENDENTS_web := demo-env
DEPENDENTS_demo-env :=

# Not the up-, down- and init- pattern targets: make skips pattern rules for phony targets.
.PHONY: up down pause nuke package deploy-agent seed-memory check-aws check-paused contract-aws tf-check \
	clean local bootstrap langfuse-env langfuse-up langfuse-down langfuse-nuke check-langfuse

ifeq ($(STACK),)
up: bootstrap $(addprefix up-,$(STACKS))
down: down-demo-env down-web down-agent
else
up: up-$(STACK)
down: down-$(STACK)
endif

# Terraform doesn't make the cache's folder itself.
$(TF_PLUGIN_CACHE_DIR):
	mkdir -p $@

bootstrap: | $(TF_PLUGIN_CACHE_DIR)
	$(call TERRAFORM,bootstrap) init -input=false
	TF_VAR_budget_email=$(call secret,INCIMESH_BUDGET_EMAIL) \
		$(call TERRAFORM,bootstrap) apply -input=false -auto-approve -var region=$(REGION)

init-%: | $(TF_PLUGIN_CACHE_DIR)
	$(call TERRAFORM,$*) init -input=false -reconfigure \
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
VARS_web = TF_VAR_state_bucket=$(STATE_BUCKET)
VARS_demo-env = TF_VAR_state_bucket=$(STATE_BUCKET)

up-%: init-%
	@test "$*" = data || (test -f dist/lambda.zip && test -f dist/agent.zip && test -f dist/demo.zip \
		&& test -f dist/gateway.json && test -f dashboard/dist/index.html) || $(MAKE) package
	$(VARS_$*) $(call TERRAFORM,$*) apply -input=false -auto-approve -var region=$(REGION)

down-%: init-%
	@for dependent in $(DEPENDENTS_$*); do \
		$(MAKE) --no-print-directory init-$$dependent >/dev/null; \
		if [ -n "$$($(call TERRAFORM,$$dependent) state list)" ]; then \
			echo "$* is still used by $$dependent: make down STACK=$$dependent first"; exit 1; \
		fi; \
	done
	$(VARS_$*) $(call TERRAFORM,$*) destroy -input=false -auto-approve -var region=$(REGION)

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
		$(call TERRAFORM,$$stack) init -backend=false -input=false -no-color >/dev/null; \
		printf '%s: ' $$stack; $(call TERRAFORM,$$stack) validate -no-color; \
	done

check-paused:
	uv run python infra/check_paused.py

contract-aws:
	INCIMESH_CONTRACT_AWS=1 uv run pytest tests/contract --no-cov -q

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
