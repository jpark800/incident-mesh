# Deploy and tear down the AWS reference (docs/ARCHITECTURE.md, "Infrastructure"). The AWS profile,
# region, budget address and OpenRouter key come from .env.

env = $(shell grep '^$(1)=' .env | cut -d= -f2-)
# For secrets: read in the recipe's shell, so make echoes the lookup, not the value.
secret = "$$(grep '^$(1)=' .env | cut -d= -f2-)"
export AWS_PROFILE := $(call env,AWS_PROFILE)
REGION := $(call env,AWS_REGION)
export AWS_REGION := $(REGION)
export AWS_DEFAULT_REGION := $(REGION)

STACKS := data agent web demo-env
STACK ?=
TERRAFORM = terraform -chdir=infra/terraform/$(1)
ACCOUNT = $(shell aws sts get-caller-identity --query Account --output text)
STATE_BUCKET = incimesh-tfstate-$(ACCOUNT)-$(REGION)
# The stacks that read a stack's outputs, so it can't go while they exist.
DEPENDENTS_data := agent web demo-env
DEPENDENTS_agent := web demo-env
DEPENDENTS_web := demo-env
DEPENDENTS_demo-env :=

# Not the up-, down- and init- pattern targets: make skips pattern rules for phony targets.
.PHONY: up down package deploy-agent seed-memory check-aws contract-aws bootstrap

ifeq ($(STACK),)
up: bootstrap $(addprefix up-,$(STACKS))
down: down-demo-env down-web down-agent
else
up: up-$(STACK)
down: down-$(STACK)
endif

bootstrap:
	$(call TERRAFORM,bootstrap) init -input=false
	TF_VAR_budget_email=$(call secret,INCIMESH_BUDGET_EMAIL) \
		$(call TERRAFORM,bootstrap) apply -input=false -auto-approve -var region=$(REGION)

init-%:
	$(call TERRAFORM,$*) init -input=false -reconfigure \
		-backend-config="bucket=$(STATE_BUCKET)" -backend-config="key=$*.tfstate" \
		-backend-config="region=$(REGION)" -backend-config="use_lockfile=true"

# Each stack gets only the variables it declares. Slack on AWS is on when .env holds the AWS
# Slack app's bot token (#132).
VARS_data = TF_VAR_email=$(call secret,INCIMESH_BUDGET_EMAIL) \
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

package:
	./infra/package.sh

deploy-agent: package up-agent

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

contract-aws:
	INCIMESH_CONTRACT_AWS=1 uv run pytest tests/contract --no-cov -q
