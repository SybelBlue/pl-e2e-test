# Getting started

## Requirements and installation

- Python 3.13 or newer
- Git 2.30 or newer
- uv 0.9 or newer

The harness depends on pytest, Pyright, Ruff, Chevron, JSON Schema, lxml, NumPy,
and PrairieLearn. PrairieLearn's Python package is currently consumed from its Git
repository, so the course project must tell uv where to resolve that dependency:

```toml
[dependency-groups]
dev = ["pl-e2e-test"]

[tool.uv.sources.prairielearn]
git = "https://github.com/PrairieLearn/PrairieLearn.git"
subdirectory = "apps/prairielearn/python"
```

Then lock and install the environment:

```sh
uv lock
uv sync
```

For local development of this package, use a path source in the consuming project:

```toml
[tool.uv.sources.pl-e2e-test]
path = "../pl-e2e-test"
editable = true
```

## Running lifecycle tests

Pass a question, a directory of questions, or an `info.json` file. Repeat
`--question-path` to select multiple roots:

```sh
uv run pl-e2e-test run \
  --question-path questions \
  --seed-count 3
```

The installed suite exposes separate `generate`, `prepare`, `references`, `render`, and `grade`
pytest markers. Put pytest selection and execution arguments after `--`:

```sh
uv run pl-e2e-test -vv run \
  --question-path questions/chapter/example \
  --fuzz-seeds -- -m render -x
```

The native reporter owns progress, capture, tracebacks, summaries, and color. Use
repeatable global `-q` or `-v` flags and `--color auto|always|never`; pytest
presentation flags such as `-q`, `-v`, `--tb`, `-r`, `--color`, and `-s` are rejected
after `--`. `NO_COLOR`, `FORCE_COLOR`, and `CLICOLOR_FORCE` are also honored.
Lifecycle results point back to course source while retaining the reproducible seed,
for example `FAILED questions/chapter/example/server.py:42 — grade [seed=12345]`.
Manual-only grade checks use the distinct `MANUAL` status and count, while remaining
skipped for JUnit consumers (`<skipped type="manual">`). They are omitted from the
short noteworthy summary so ordinary `SKIPPED` entries and their reasons stay visible.

To preview the terminal UX without a PrairieLearn course or network access, run:

```sh
uv run python scripts/demo_cli.py
uv run python scripts/demo_cli.py --color always mixed verbose cli-error
uv run python scripts/demo_cli.py --list
```

The demo covers help and CLI errors plus passing, failing, skipped, xfailed/xpassed,
warning, collection-error, empty-selection, quiet, verbose, and aggregate shard progress
output.

`--fuzz-seeds` creates and reports a random 64-bit master seed. Reproduce the same
variant set with `--fuzz-seed N`. Without either option, deterministic seeds start at
zero. Question metadata with `singleVariant: true` always uses seed zero.
