ENV ?= local

ifeq ($(ENV),local)
	env_file := $(or $(wildcard .env),.env.example)
else ifeq ($(ENV),staging)
	env_file := $(or $(wildcard .env.staging),.env.staging.example)
else
	$(error ENV must be local or staging)
endif

compose := docker compose --env-file $(env_file)

.PHONY: help up down restart status logs validate test

help:
	@echo "Usage: make <target> [ENV=local|staging]"
	@echo "Selected: $(ENV) ($(env_file))"
	@echo "  up        Start the stack and wait for health"
	@echo "  down      Remove the stack and its network"
	@echo "  restart   Validate and recreate the stack"
	@echo "  status    List all containers in the stack"
	@echo "  logs      Show the last 100 Nginx log lines"
	@echo "  validate  Check Compose and Nginx configuration"
	@echo "  test      Run smoke tests for both example environments"

up:
	$(compose) up -d --wait --wait-timeout 45

down:
	$(compose) down

restart: validate
	$(compose) up -d --force-recreate --wait --wait-timeout 45

status:
	$(compose) ps --all

logs:
	$(compose) logs --tail 100 nginx

validate:
	$(compose) config -q
	$(compose) run --rm --no-deps -T --entrypoint nginx nginx -t

test:
	sh tests/smoke.sh
