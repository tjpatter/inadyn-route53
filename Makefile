# inadyn-route53 — Makefile
#
# Packages the Lambda function and deploys (or updates) the CloudFormation stack.
#
# Usage:
#   make deploy \
#     HOSTED_ZONE_ID=Z1234567890ABC \
#     HOSTNAME=home.example.com \
#     DDNS_USERNAME=myuser \
#     DDNS_PASSWORD=mysecretpassword
#
# All variables can also be exported from the shell environment instead of
# being passed on the command line.
#
# Targets:
#   deploy         Package and deploy (or update) the stack   [default]
#   package        Package only — uploads Lambda zip and writes .packaged-template.yaml
#   create-bucket  Create the S3 deployment bucket if it does not exist
#   outputs        Print the CloudFormation stack outputs
#   delete         Delete the CloudFormation stack (log group is retained)
#   help           Show this help

# ── Configurable variables ───────────────────────────────────────────────────

## CloudFormation stack name. Change this to deploy multiple independent
## instances in the same account/region.
STACK_NAME      ?= inadyn-route53

## AWS region for the Lambda, CloudFormation stack, and deployment bucket.
## Route53 is global, so the region only affects Lambda and CloudWatch.
AWS_REGION      ?= us-east-1

## DNS record TTL in seconds (CloudFormation parameter DnsRecordTtl).
DNS_TTL         ?= 60

## CloudWatch log retention in days (CloudFormation parameter LogRetentionDays).
LOG_RETENTION   ?= 90

# ── Required variables (no defaults) ────────────────────────────────────────
# HOSTED_ZONE_ID  - Route53 Hosted Zone ID (e.g. Z1234567890ABC)
# HOSTNAME        - FQDN to manage      (e.g. home.example.com)
# DDNS_USERNAME   - DDNS auth username
# DDNS_PASSWORD   - DDNS auth password

# ── Derived variables ────────────────────────────────────────────────────────
AWS_ACCOUNT_ID    := $(shell aws sts get-caller-identity \
                       --query Account --output text 2>/dev/null)
DEPLOYMENT_BUCKET ?= $(STACK_NAME)-deploy-$(AWS_ACCOUNT_ID)
PACKAGED_TEMPLATE := .packaged-template.yaml

.PHONY: all deploy package create-bucket outputs delete check-required help

all: deploy

# ── Deploy ───────────────────────────────────────────────────────────────────
deploy: check-required package
	@echo ">>> Deploying stack '$(STACK_NAME)' in $(AWS_REGION)..."
	aws cloudformation deploy \
		--template-file $(PACKAGED_TEMPLATE) \
		--stack-name    $(STACK_NAME) \
		--capabilities  CAPABILITY_NAMED_IAM \
		--region        $(AWS_REGION) \
		--no-fail-on-empty-changeset \
		--parameter-overrides \
			HostedZoneId=$(HOSTED_ZONE_ID) \
			Hostname=$(HOSTNAME) \
			DdnsUsername=$(DDNS_USERNAME) \
			DdnsPassword=$(DDNS_PASSWORD) \
			DnsRecordTtl=$(DNS_TTL) \
			LogRetentionDays=$(LOG_RETENTION)
	@echo ""
	@$(MAKE) --no-print-directory outputs

# ── Package ──────────────────────────────────────────────────────────────────
package: create-bucket
	@echo ">>> Packaging Lambda code and uploading to s3://$(DEPLOYMENT_BUCKET)..."
	aws cloudformation package \
		--template-file        template.yaml \
		--s3-bucket            $(DEPLOYMENT_BUCKET) \
		--s3-prefix            $(STACK_NAME) \
		--output-template-file $(PACKAGED_TEMPLATE) \
		--region               $(AWS_REGION)

# ── Create deployment bucket ─────────────────────────────────────────────────
create-bucket:
	@if [ -z "$(AWS_ACCOUNT_ID)" ]; then \
		echo "ERROR: Could not determine AWS account ID. Check your AWS credentials."; \
		exit 1; \
	fi
	@echo ">>> Ensuring deployment bucket exists: $(DEPLOYMENT_BUCKET)"
	@aws s3api head-bucket \
		--bucket $(DEPLOYMENT_BUCKET) \
		--region $(AWS_REGION) 2>/dev/null \
	|| aws s3 mb s3://$(DEPLOYMENT_BUCKET) --region $(AWS_REGION)
	@aws s3api put-bucket-versioning \
		--bucket $(DEPLOYMENT_BUCKET) \
		--versioning-configuration Status=Enabled \
		--region $(AWS_REGION)

# ── Show stack outputs ────────────────────────────────────────────────────────
outputs:
	@echo ">>> Stack outputs for '$(STACK_NAME)':"
	@aws cloudformation describe-stacks \
		--stack-name $(STACK_NAME) \
		--region     $(AWS_REGION) \
		--query      'Stacks[0].Outputs[*].[OutputKey,OutputValue]' \
		--output     table 2>/dev/null \
	|| echo "(Stack not yet deployed or outputs unavailable)"

# ── Delete stack ──────────────────────────────────────────────────────────────
delete:
	@echo ">>> This will delete stack '$(STACK_NAME)' and all its resources."
	@echo "    The CloudWatch log group will be retained."
	@echo ""
	@printf "    Type the stack name to confirm: "; \
		read confirm; \
		[ "$$confirm" = "$(STACK_NAME)" ] \
		|| { echo "Aborted."; exit 1; }
	aws cloudformation delete-stack \
		--stack-name $(STACK_NAME) \
		--region     $(AWS_REGION)
	@echo ">>> Waiting for deletion to complete..."
	aws cloudformation wait stack-delete-complete \
		--stack-name $(STACK_NAME) \
		--region     $(AWS_REGION)
	@echo ">>> Stack deleted."

# ── Validate required variables ───────────────────────────────────────────────
check-required:
	@test -n "$(HOSTED_ZONE_ID)"  || { echo "ERROR: HOSTED_ZONE_ID is required";  exit 1; }
	@test -n "$(HOSTNAME)"        || { echo "ERROR: HOSTNAME is required";        exit 1; }
	@test -n "$(DDNS_USERNAME)"   || { echo "ERROR: DDNS_USERNAME is required";   exit 1; }
	@test -n "$(DDNS_PASSWORD)"   || { echo "ERROR: DDNS_PASSWORD is required";   exit 1; }

# ── Help ──────────────────────────────────────────────────────────────────────
help:
	@echo "inadyn-route53 — deployment targets"
	@echo ""
	@echo "  make deploy         Package and deploy (or update) the stack"
	@echo "  make package        Package Lambda code only"
	@echo "  make create-bucket  Create S3 deployment bucket"
	@echo "  make outputs        Print CloudFormation stack outputs"
	@echo "  make delete         Delete the CloudFormation stack"
	@echo ""
	@echo "Required variables (pass on CLI or export from shell):"
	@echo "  HOSTED_ZONE_ID   Route53 Hosted Zone ID"
	@echo "  HOSTNAME         FQDN to manage (e.g. home.example.com)"
	@echo "  DDNS_USERNAME    DDNS client username"
	@echo "  DDNS_PASSWORD    DDNS client password"
	@echo ""
	@echo "Optional variables (current values shown):"
	@echo "  STACK_NAME       $(STACK_NAME)"
	@echo "  AWS_REGION       $(AWS_REGION)"
	@echo "  DNS_TTL          $(DNS_TTL)"
	@echo "  LOG_RETENTION    $(LOG_RETENTION)"
	@echo "  DEPLOYMENT_BUCKET $(DEPLOYMENT_BUCKET)"
