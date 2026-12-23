# pl-e2e-test

[![Documentation Status](https://app.readthedocs.org/projects/pl-e2e-test/badge/?version=latest)](https://pl-e2e-test.readthedocs.io/en/latest/)

`pl-e2e-test` fuzzes PrairieLearn v3 questions through their real Python
generate, prepare, render, parse, grade, test, and file phases. It installs the
`pl-e2e-test` command and the reusable `pl_e2e_test` Python API.

Python callers upgrading from earlier releases should change imports from
`prairielearn_e2e` to `pl_e2e_test`.

**Documentation: <https://pl-e2e-test.readthedocs.io/en/latest/>**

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
| [Parallel runs](https://pl-e2e-test.readthedocs.io/en/latest/parallel.html) | Local workers, CI sharding, and merged reports |
| [PrairieLearn runtime](https://pl-e2e-test.readthedocs.io/en/latest/runtime.html) | Revision selection, installed instances, and caches |
| [Configuration](https://pl-e2e-test.readthedocs.io/en/latest/configuration.html) | Harness settings, lifecycle contracts, custom elements, and question-local settings |
| [Diff-based fuzzing](https://pl-e2e-test.readthedocs.io/en/latest/diff.html) | Selecting changed questions and configuring `diffignore` |
| [Python API](https://pl-e2e-test.readthedocs.io/en/latest/api.html) | Public classes and functions |
| [Development and publishing](https://pl-e2e-test.readthedocs.io/en/latest/development.html) | Local checks and release workflow |

## Development

```sh
make install
make test
make docs
make smoke-dist
```

`make docs` builds the site in `docs/_build/html` with warnings treated as errors.
