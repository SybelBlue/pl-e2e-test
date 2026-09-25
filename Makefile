UV ?= uv
VERSION ?=
REMOTE ?= origin
ALLOW_PREBUMPED_VERSION ?= 0
RELEASE_TAG ?=

.PHONY: test format build smoke-dist publish-local publish-version publish-self-hosted runner-build runner-start runner-ensure runner-stop runner-remove runner-status runner-logs clean-runner

test:
	$(UV) run --active pytest
	$(UV) run --active pyright
	$(UV) run --active ruff check .
	$(UV) run --active ruff format --check .

format:
	$(UV) run --active ruff check --fix .
	$(UV) run --active ruff format .

build:
	$(UV) build --no-sources

smoke-dist: build
	$(UV) run --active python scripts/smoke_dist.py

# Publish the version already present in pyproject.toml directly from this machine.
# UV_PUBLISH_TOKEN (or another uv-supported credential source) must be configured.
publish-local: test smoke-dist
	@UV="$(UV)" $(UV) run --active python scripts/publish_dist.py

# Create and push a release commit and tag. The tag starts the GitHub-hosted workflow.
publish-version:
	@UV="$(UV)" ALLOW_PREBUMPED_VERSION="$(ALLOW_PREBUMPED_VERSION)" bash ./scripts/publish-version.sh "$(VERSION)" "$(REMOTE)"

# Republish an existing tag through the local Dockerized Actions runner.
publish-self-hosted: runner-ensure
	@test -n "$(RELEASE_TAG)" || { echo 'RELEASE_TAG is required (for example, v0.1.0)' >&2; exit 2; }
	gh workflow run publish.yml --ref main -f release_tag="$(RELEASE_TAG)" -f runner=self-hosted

runner-build:
	@bash scripts/manage_self_hosted_runner.sh build

runner-start:
	@bash scripts/manage_self_hosted_runner.sh start

runner-ensure:
	@bash scripts/manage_self_hosted_runner.sh ensure

runner-stop:
	@bash scripts/manage_self_hosted_runner.sh stop

runner-remove:
	@bash scripts/manage_self_hosted_runner.sh remove

runner-status:
	@bash scripts/manage_self_hosted_runner.sh status

runner-logs:
	@bash scripts/manage_self_hosted_runner.sh logs

clean-runner:
	@bash scripts/manage_self_hosted_runner.sh clean
