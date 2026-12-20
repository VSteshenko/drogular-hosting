ENV ?= local
project := drogular-hosting

ifeq ($(ENV),local)
	env_file := $(or $(wildcard .env),.env.example)
else ifeq ($(ENV),staging)
	project := drogular-hosting-staging
	env_file := $(or $(wildcard .env.staging),.env.staging.example)
else ifeq ($(ENV),production)
	env_file := $(or $(wildcard .env.production),.env.production.example)
	project := drogular-hosting-production
	overlay := -f compose.production.yaml
else
	$(error ENV must be local, staging or production)
endif

compose := docker compose --env-file $(env_file) -p $(project) -f compose.yaml $(overlay)

.PHONY: website-image verify-website build-website help up down restart status logs validate test test-integration

help:
	@echo "Usage: make <target> [ENV=local|staging|production]"
	@echo "Selected: $(ENV) ($(env_file))"
	@echo "  build-website  Build the locked Website commit"
	@echo "  verify-website Compare two local builds and tag the result"
	@echo "  website-image  Print the locked Website tag"
	@echo "  up        Start the stack and wait for health"
	@echo "  down      Remove the stack and its network"
	@echo "  restart   Validate and recreate the stack"
	@echo "  status    List all containers in the stack"
	@echo "  logs      Show the last 100 log lines per service"
	@echo "  validate  Check Compose and Nginx configuration"
	@echo "  test      Run smoke tests for all three example environments"
	@echo "  test-integration  Run smoke, HTTP and recovery checks"

up:
	$(compose) up -d --wait --wait-timeout 45

down:
	$(compose) down

restart: validate
	$(compose) up -d --force-recreate --wait --wait-timeout 45

status:
	$(compose) ps --all

logs:
	$(compose) logs --tail 100

validate:
	$(compose) config -q
	$(compose) run --rm --no-deps -T --entrypoint nginx nginx -t

test:
	sh tests/smoke.sh

test-integration:
	sh tests/smoke.sh integration

build-website:
	sh scripts/build-website.sh

verify-website:
	sh scripts/build-website.sh verify

website-image:
	@sh scripts/build-website.sh print
