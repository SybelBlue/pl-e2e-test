# pl-e2e-test

[![Documentation Status](https://app.readthedocs.org/projects/pl-e2e-test/badge/?version=latest)](https://pl-e2e-test.readthedocs.io/en/latest/)

`pl-e2e-test` tests PrairieLearn v3 questions against PrairieLearn's Python
element runtime. It runs the generate, prepare, render, parse, grade, test, and
file phases across multiple variants to find errors that depend on a particular
seed. Use the `pl-e2e-test` command in a course repository or call the
`pl_e2e_test` Python API.

Runs can use reproducible seeds, select questions changed in a Git diff, and
split work across local processes or CI jobs. Failed checks report the question,
phase, and seed so you can replay the variant.

Python callers upgrading from earlier releases should change imports from
`prairielearn_e2e` to `pl_e2e_test`.

**[Documentation](https://pl-e2e-test.readthedocs.io/en/latest/)** ·
**[Source code](https://github.com/SybelBlue/pl-e2e-test)** ·
**[Issue tracker](https://github.com/SybelBlue/pl-e2e-test/issues)**

## Quick start

Requires Python 3.13+, Git 2.30+, and uv 0.9+. Add the package to the
course's `pyproject.toml`:

```toml
[dependency-groups]
dev = ["pl-e2e-test"]

[tool.uv.sources.prairielearn]
git = "https://github.com/PrairieLearn/PrairieLearn.git"
subdirectory = "apps/prairielearn/python"
```

Then lock the environment and run a question or directory of questions:

```sh
uv lock
uv sync
uv run pl-e2e-test run --question-path questions --seed-count 3
```

Use `uv run pl-e2e-test help` for command help. See the
[getting started guide](https://pl-e2e-test.readthedocs.io/en/latest/getting-started.html)
for installation, running options, and seed replay.

## Guides

| Topic | What it covers |
| --- | --- |
| [Use in CI](https://pl-e2e-test.readthedocs.io/en/latest/use-in-ci.html) | GitHub Actions, CI sharding, and merged JUnit reports |
| [Parallel runs](https://pl-e2e-test.readthedocs.io/en/latest/parallel.html) | Local workers and parallel Python calls |
| [PrairieLearn runtime](https://pl-e2e-test.readthedocs.io/en/latest/runtime.html) | Revision selection, installed instances, and caches |
| [Configuration](https://pl-e2e-test.readthedocs.io/en/latest/configuration.html) | Harness settings, lifecycle contracts, custom elements, and question-local settings |
| [Diff-based fuzzing](https://pl-e2e-test.readthedocs.io/en/latest/diff.html) | Selecting changed questions and configuring `diffignore` |
| [Python API](https://pl-e2e-test.readthedocs.io/en/latest/api.html) | Public classes and functions |

## Development and publishing

This project uses uv 0.9 or newer:

```sh
make install
make test
make docs
make format
make smoke-dist
```

`make test` runs pytest, Pyright, Ruff linting, and Ruff's formatting check.
`make docs` builds the site in `docs/_build/html` with warnings treated as errors.
`make smoke-dist` builds both distribution formats, installs each without dependencies
into an isolated target, and imports it using the locked development dependencies.

For local development of this package, use a path source in the consuming course's
`pyproject.toml`:

```toml
[tool.uv.sources.pl-e2e-test]
path = "../pl-e2e-test"
editable = true
```

To preview the terminal UX without a PrairieLearn course or network access, run:

```sh
uv run python scripts/demo_cli.py
uv run python scripts/demo_cli.py --color always mixed verbose cli-error
uv run python scripts/demo_cli.py --list
```

The demo covers help and CLI errors plus passing, failing, skipped, xfailed/xpassed,
warning, collection-error, empty-selection, quiet, verbose, and aggregate shard progress
output.

### Publishing

Configure the PyPI project to trust the `publish.yml` workflow in the GitHub `pypi`
environment. Releases must start from a clean `main` that is synchronized with
`origin/main`, with `gh` authenticated and the publishing workflow available. To bump
the current version, run one of:

```sh
make publish patch
make publish minor
make publish major
```

If the synchronized commit already contains the intended, not-yet-tagged version, use:

```sh
make publish current
```

The release command runs the shared `make release-check` gate, updates
`pyproject.toml` and `uv.lock` when needed, creates a release commit and annotated tag,
atomically pushes `main` and the tag, and watches the trusted-publishing workflow to
completion. Preview the full process without changing files, refs, remotes, or workflows
with:

```sh
make publish patch DRY_RUN=1
```

Read the Docs builds `latest` from `main` and tracks the newest final `vX.Y.Z` tag
as `stable`. To keep each release's documentation available at `/en/vX.Y.Z/`, add an
automation rule in the Read the Docs project's **Settings → Automation rules**:
select **Tag**, use the custom match
`^v[0-9]+\.[0-9]+\.[0-9]+(?:a[0-9]+|b[0-9]+|rc[0-9]+)?$`, and choose
**Activate version**. Leave webhook file filters unset so version-only release
commits also build. The rule applies to new tags; activate any existing tag with docs
manually in **Versions**. The `v0.3.0` tag predates the docs setup, so the first
versioned docs build will be for a later release. Confirm the new `/en/vX.Y.Z/` page
and `/en/stable/` after publishing a final release.

If the release tag exists but trusted publishing needs to be dispatched again, run
`make publish-pypi`. This validates that the tag matches the current version and is
reachable from `origin/main`, then dispatches and watches a new workflow run.

#### Local self-hosted GitHub runner

The same trusted-publishing workflow can run on a repository-scoped Linux ARM64 runner
inside Docker. The container has no host mounts and does not receive the Docker socket.
Authenticate `gh` with repository administration permission, then run:

```sh
make publish-self-hosted
```

The current version's tag must already exist. This ensures the local runner is online,
dispatches `publish.yml` from `main` with the `self-hosted` runner choice, and watches
the run. `make runner-ensure` starts Docker Desktop on macOS when needed and repairs the
runner before dispatch. Other lifecycle commands are `runner-status`, `runner-stop`,
`runner-remove`, `runner-logs`, and `clean-runner`.
