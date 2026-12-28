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

https := docker compose -p drogular-hosting-https --env-file .env.production.example -f compose.yaml -f compose.production.yaml -f compose.https.yaml

export LAYOUT ?= local
export SERVER_ROOT ?= /
multi_base := compose.multisite.yaml
multi_env := --env-file .env.production.example
ifeq ($(LAYOUT),server)
server_prefix := $(patsubst %/,%,$(SERVER_ROOT))
override MULTI_DIR := $(server_prefix)/var/lib/drogular-hosting
override SITES_DIR := $(server_prefix)/etc/drogular-hosting/sites
export MULTI_DIR SITES_DIR
empty :=
space := $(empty) $(empty)
active_release := $(server_prefix)/opt/drogular-hosting/current
ifneq ($(wildcard $(subst $(space),\$(space),$(active_release))/compose.multisite.yaml),)
multi_base := "$(active_release)/compose.multisite.yaml"
multi_env := --env-file "$(active_release)/.env.production.example"
endif
multi_env += --env-file "$(server_prefix)/etc/drogular-hosting/hosting.env"
multi_project := drogular-hosting-server
else ifeq ($(LAYOUT),local)
export MULTI_DIR := $(CURDIR)/.multisite
multi_project := drogular-hosting-multi
else
$(error Expected LAYOUT=local or server)
endif
private_multi := docker compose -p $(multi_project) $(multi_env) -f $(multi_base) -f "$(MULTI_DIR)/compose.json" $(multi_extra)
multi := $(private_multi)
ifeq ($(LAYOUT),server)
ifneq ($(wildcard $(subst $(space),\$(space),$(MULTI_DIR))/ingress.yaml),)
multi += -f "$(MULTI_DIR)/ingress.yaml"
endif
endif

update_targets := site-update-plan site-update site-watch
.PHONY: $(update_targets) update-check test-updates
site_targets := site-list site-up site-down site-restart site-status site-logs
.PHONY: $(site_targets)
.PHONY: check-lock pin-website ci package-images registry-plan test-registry registry-check
.PHONY: verify-multisite test-release multi-config multi-validate build-multisite multi-up multi-down multi-status test-multisite
.PHONY: test-https https-up https-down https-status
.PHONY: website-image verify-website build-website help up down restart status logs validate test test-integration

help:
	@echo "  offsite-init / offsite-backup / offsite-list / offsite-check  Encrypted network backups"
	@echo "  dr-fetch / dr-data / dr-verify SNAPSHOT=<id>  Stage, recover and verify"
	@echo "  secret-set SITE=name KEY=NAME_FILE  Store or rotate a declared secret from stdin"
	@echo "  secrets-check  Validate all declared secret sources"
	@echo "  ingress-monitor [INGRESS_MONITOR=preview|dns|public|server]  Check mapped domains"
	@echo "  tls-history [LIMIT=20]  Show ACME attempts"
	@echo "  monitor-dashboard [INTERVAL=5] [COUNT=1]  Live local or server terminal dashboard"
	@echo "  server-monitor / server-health  Live host and site metrics or health summary"
	@echo "  server-monitor-history [LIMIT=20]  Read server samples from SQLite"
	@echo "  server-services-plan / server-services-install  Preview or install systemd units"
	@echo "  server-services-status / server-services-uninstall  Inspect or remove managed units"
	@echo "  test-services  Test unit management and scheduled maintenance"
	@echo "  server-plan / server-up VERSION=vX.Y.Z  Preview or install a verified server release"
	@echo "  server-status  Check the installed server release and live services"
	@echo "  server-layout / server-init  Preview or create server paths under SERVER_ROOT (default /)"
	@echo "  LAYOUT=server  Use initialized server paths for multi-site commands"
	@echo "  server-check  Report Linux ARM64/AMD64 server readiness as JSON"
	@echo "  tls-issue / tls-status / tls-renew  Manage local or server certificates"
	@echo "  tls-timer-plan / test-acme  Preview user timer or test local ACME in Docker"
	@echo "  ingress-challenge / ingress-enable  Start HTTP-01 or HTTPS (public in server mode)"
	@echo "  ingress-status / ingress-disable  Inspect or disable ingress"
	@echo "  test-server-ingress  Test the server workflow with isolated Pebble"
	@echo "  test-ingress-nginx  Exercise isolated routing and rollback in Docker"
	@echo "  ingress-plan  Preview domain mappings offline (local or server)"
	@echo "  ingress-check  Check DNS and host ports with PUBLIC_IPV4 and optional BIND_IPV4"
	@echo "  test-ingress  Test domain planning and readiness offline"
	@echo "  test-server  Run server readiness tests without a live Docker engine"
	@echo "  monitor-watch [INTERVAL=60] [COUNT=0] [KEEP=1440]  Record health and resource samples"
	@echo "  monitor-history [LIMIT=20]  Show newest samples first"
	@echo "  monitor  Report multi-site health as JSON"
	@echo "  restore-plan / restore BACKUP=<file> [CONFIRM=<plan token>]  Preview or restore configuration"
	@echo "  backup-watch [INTERVAL=86400] [COUNT=0] [KEEP=7]  Schedule and rotate snapshots"
	@echo "  backup / backup-verify BACKUP=<file>  Save or check a configuration snapshot"
	@echo "Usage: make <target> [ENV=local|staging|production]"
	@echo "Selected: $(ENV) ($(env_file))"
	@echo "  check-lock  Check the Website revision and default image tags"
	@echo "  pin-website REVISION=<sha>  Update the locked Website commit"
	@echo "  ci  Check pins, build both applications and run release tests"
	@echo "  registry-plan VERSION=vX.Y.Z  Print GHCR tags without pushing"
	@echo "  test-registry  Check push and pull with a temporary local registry"
	@echo "  package-images  Export both application images and checksums"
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
	@echo "  https-up / https-status / https-down  Manage the local HTTPS stack"
	@echo "  build-multisite  Build Website and Mini Store"
	@echo "  verify-multisite  Recompile both applications and compare image IDs"
	@echo "  test-release  Run single-site, HTTPS and multi-site regression suites"
	@echo "  site-update-plan / site-update SITE=<name> [RELEASE=<file>]  Preview or apply a release"
	@echo "  site-watch SITE=<name> [INTERVAL=900]  Watch for stable releases"
	@echo "  test-updates  Verify deployments against a temporary local registry"
	@echo "  site-list  List configured site names and URLs"
	@echo "  site-up / site-down / site-restart SITE=<name>  Manage one application"
	@echo "  site-status / site-logs SITE=<name>  Inspect one application"
	@echo "  multi-validate  Validate site files, Compose and Nginx"
	@echo "  multi-up / multi-status / multi-down  Manage sites behind Nginx"
	@echo "  test-multisite  Check isolated sites on temporary ports"
	@echo "  test-https  Verify HTTPS in a temporary stack"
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

https-up:
	sh scripts/local-tls.sh
	$(https) run --rm --no-deps -T --entrypoint nginx nginx -t
	$(https) up -d --wait --wait-timeout 60
	$(https) exec -T nginx nginx -s reload

https-status:
	$(https) ps --all

https-down:
	$(https) down

test-https:
	sh tests/https.sh

build-multisite: build-website
	sh scripts/build-website.sh build mini-store

verify-multisite: verify-website
	sh scripts/build-website.sh verify mini-store

test-release: test-integration test-https test-multisite test-ingress-nginx test-acme test-server-ingress

.PHONY: server-layout server-init layout-check multi-existing
server-layout server-init:
	@python3 -B scripts/layout.py $@

ifeq ($(LAYOUT),server)
layout-check:
	@python3 -B scripts/layout.py check

multi-config multi-existing $(site_targets) $(update_targets) monitor monitor-watch monitor-history backup backup-watch restore-plan restore: layout-check
endif

multi-config:
	python3 -B scripts/sites.py

multi-validate: multi-config
	$(multi) config -q
	sh scripts/local-tls.sh multisite
	$(multi) run --rm --no-deps -T --entrypoint nginx nginx -t

multi-up: multi-validate
	$(multi) up -d --wait --wait-timeout 60
	$(multi) exec -T nginx nginx -s reload

multi-existing:
	@test -f "$(MULTI_DIR)/compose.json" || python3 -B scripts/sites.py

multi-status: multi-existing
	$(multi) ps --all

multi-down: multi-existing
	$(multi) down --remove-orphans

test-multisite:
	python3 -B tests/sites.py
	sh tests/multisite.sh
	sh tests/layout.sh

$(site_targets):
	@python3 -B scripts/site-control.py $@ $(multi)

check-lock:
	@python3 scripts/website_lock.py
	@python3 -B tests/website_lock.py

pin-website:
	@python3 scripts/website_lock.py --set "$$REVISION"

service_targets := server-services-plan server-services-install server-services-status server-services-uninstall
.PHONY: $(service_targets) server-tls server-update test-services
$(service_targets):
	@python3 -B scripts/services.py $@

server-tls server-update:
	@python3 -B scripts/maintenance.py $@ $(multi)

test-services:
	python3 -B tests/services.py

.PHONY: server-plan server-up server-status test-bootstrap
server-plan server-up server-status:
	@LAYOUT=server python3 -B scripts/bootstrap.py $@

test-bootstrap:
	sh tests/bootstrap.sh

.PHONY: server-check test-server
server-check:
	@python3 -B scripts/server.py

test-server:
	python3 -B tests/server.py
	python3 -B tests/layout.py
	python3 -B tests/bootstrap.py

preview_targets := tls-timer-plan tls-issue tls-renew tls-status ingress-enable ingress-challenge ingress-status ingress-disable
.PHONY: $(preview_targets) test-ingress-nginx test-acme test-server-ingress
test-server-ingress:
	python3 -B tests/ingress_server.py

test-acme:
	python3 -B tests/ingress_acme.py

test-ingress-nginx:
	python3 -B tests/ingress_nginx.py

ifeq ($(LAYOUT),server)
$(preview_targets):
	@python3 -B scripts/ingress_server.py $@ $(private_multi)
else
$(preview_targets):
	@python3 -B scripts/ingress_preview.py $@
endif

.PHONY: ingress-plan ingress-check test-ingress
ingress-check:
	@python3 -B scripts/ingress_check.py

ingress-plan:
	@python3 -B scripts/ingress.py

test-ingress:
	python3 -B tests/ingress.py
	python3 -B tests/ingress_check.py

ci: test-ingress test-server test-services operations-check check-lock registry-check update-check
	$(MAKE) build-multisite
	$(MAKE) test-release

package-images: check-lock
	bash scripts/package-images.sh

registry-plan:
	@python3 -B scripts/registry.py plan --version "$$VERSION"

registry-check:
	python3 -B tests/registry.py

test-registry: registry-check package-images
	sh tests/registry.sh

$(update_targets):
	@python3 -B scripts/deploy.py $@ $(multi)

update-check:
	python3 -B tests/deploy.py

test-updates: update-check package-images
	sh tests/registry.sh updates

offsite_targets := offsite-init offsite-backup offsite-list offsite-check dr-fetch dr-data dr-verify
.PHONY: $(offsite_targets) test-offsite test-dr
$(offsite_targets):
	@python3 -B scripts/offsite.py $@ $(multi)

test-dr:
	python3 -B tests/disaster.py

test-offsite:
	python3 -B tests/offsite.py

.PHONY: secret-set secrets-check
secret-set secrets-check:
	@python3 -B scripts/site_secrets.py $@

.PHONY: ingress-monitor tls-history
ingress-monitor:
	@python3 -B scripts/operations.py $@ $(multi)
tls-history:
	@python3 -B scripts/operations.py $@

.PHONY: monitor-dashboard
monitor-dashboard:
	@python3 -B scripts/dashboard.py $(multi)

host_targets := server-monitor server-monitor-history server-health
.PHONY: $(host_targets)
ifeq ($(LAYOUT),server)
$(host_targets): layout-check
	@python3 -B scripts/operations.py $@ $(multi)
else
$(host_targets):
	@$(MAKE) -s --no-print-directory LAYOUT=server $@
endif

.PHONY: monitor monitor-watch monitor-history backup backup-watch backup-verify operations-check
monitor monitor-watch monitor-history:
	@python3 -B scripts/operations.py $@ $(multi)

backup backup-watch backup-verify:
	@python3 -B scripts/operations.py $@

.PHONY: restore-plan restore
restore-plan restore:
	@python3 -B scripts/restore.py $@

operations-check:
	python3 -B tests/ingress_monitor.py
	python3 -B tests/site_secrets.py
	python3 -B tests/dashboard.py
	python3 -B tests/host_metrics.py
	python3 -B tests/operations.py
	python3 -B tests/restore.py
