SHELL := /bin/bash

UV ?= uv

# `make publish patch` passes the release mode as an extra goal; see the no-op
# targets below.
RELEASE_MODE := $(filter current major minor patch,$(MAKECMDGOALS))

.DEFAULT_GOAL := help
.PHONY: help install test docs format format-check build smoke-dist release-check publish \
	publish-pypi publish-self-hosted current major minor patch runner-build \
	runner-start runner-ensure runner-stop runner-remove runner-status runner-logs \
	clean-runner

ifneq ($(filter publish-pypi,$(MAKECMDGOALS)),)
ifneq ($(words $(MAKECMDGOALS)),1)
$(error publish-pypi must run alone; use 'make publish-pypi')
endif
endif

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*## "} {printf "  \033[36m%-23s\033[0m %s\n", $$1, $$2}'

install: ## Install the locked development environment
	$(UV) sync --locked --dev

test: ## Run tests, type checks, lint, and formatting checks
	$(UV) run --active pytest
	$(UV) run --active pyright
	$(UV) run --active ruff check .
	$(UV) run --active ruff format --check .

docs: ## Build documentation with warnings treated as errors
	$(UV) run --active --group docs sphinx-build -W --keep-going -b html docs docs/_build/html

format: ## Format and autofix Python sources with Ruff
	$(UV) run --active ruff check --fix .
	$(UV) run --active ruff format .

format-check: ## Verify Python formatting without writing
	$(UV) run --active ruff format --check .

build: ## Build clean wheel and source distributions
	$(UV) build --no-sources --clear

smoke-dist: build ## Build and smoke-test both distribution formats
	$(UV) run --active python scripts/smoke_dist.py

release-check: ## Run every release gate and verify both distributions
	$(UV) lock --check
	$(MAKE) test
	$(MAKE) docs
	$(MAKE) smoke-dist
	git diff --check

publish: ## Bump or use the current version, then tag and publish [DRY_RUN=1]
	@if [ "$(words $(RELEASE_MODE))" != 1 ] || [ "$(words $(filter-out publish current major minor patch,$(MAKECMDGOALS)))" != 0 ]; then \
		echo "usage: make publish current|patch|minor|major [DRY_RUN=1]" >&2; exit 2; \
	fi
	@UV="$(UV)" DRY_RUN="$(DRY_RUN)" bash ./scripts/release.sh $(RELEASE_MODE)

publish-pypi: ## Dispatch and watch PyPI publishing for the current release tag
	@UV="$(UV)" DRY_RUN="$(DRY_RUN)" bash ./scripts/release.sh --resume-pypi

publish-self-hosted: runner-ensure ## Retry PyPI publishing on the local runner
	@UV="$(UV)" PUBLISH_RUNNER=self-hosted bash ./scripts/release.sh --resume-pypi

# Release-mode words for `make publish <mode>`; they do nothing on their own.
current major minor patch:
	@:

runner-build: ## Build the local GitHub Actions runner image
	@bash scripts/manage_self_hosted_runner.sh build

runner-start: ## Start and register the local GitHub Actions runner
	@bash scripts/manage_self_hosted_runner.sh start

runner-ensure: ## Ensure the local GitHub Actions runner is online
	@bash scripts/manage_self_hosted_runner.sh ensure

runner-stop: ## Stop the local GitHub Actions runner
	@bash scripts/manage_self_hosted_runner.sh stop

runner-remove: ## Remove the local runner and its GitHub registration
	@bash scripts/manage_self_hosted_runner.sh remove

runner-status: ## Show local and GitHub runner status
	@bash scripts/manage_self_hosted_runner.sh status

runner-logs: ## Follow local GitHub Actions runner logs
	@bash scripts/manage_self_hosted_runner.sh logs

clean-runner: ## Remove all local runner resources and registration
	@bash scripts/manage_self_hosted_runner.sh clean
