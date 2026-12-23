# Getting started

## Requirements and installation

- Python 3.13 or newer
- Git 2.30 or newer
- uv 0.9 or newer

In your course project's `pyproject.toml`, add the package to the development group
and tell uv where to resolve PrairieLearn's Python package:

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

## Run your first tests

Pass a question, a directory of questions, or an `info.json` file. Repeat
`--question-path` to select multiple roots:

```sh
uv run pl-e2e-test run \
  --question-path questions \
  --seed-count 3
```

The command exits unsuccessfully when a check fails. To run one question or a subset
of lifecycle checks, use a narrower path and put pytest selection options after `--`:

```sh
uv run pl-e2e-test -vv run \
  --question-path questions/chapter/example \
  --fuzz-seeds -- -m render -x
```

The installed suite exposes `generate`, `prepare`, `references`, `render`, and `grade`
pytest markers. Use the tool's global `-q`, `-v`, and `--color` options for terminal
output; pytest presentation options are not supported after `--`. Results include the
source location and seed, for example
`FAILED questions/chapter/example/server.py:42 — grade [seed=12345]`.

The course does not need to include `.prairielearn/schemas/infoQuestion.json` to start
testing. When absent, the harness caches and uses the question schema from its selected
PrairieLearn revision. The first retrieval may need network access; an existing course
schema takes precedence.

## Replay a variant

`--fuzz-seeds` creates and reports a random 64-bit master seed. Reproduce the same
variant set with `--fuzz-seed N`. Without either option, deterministic seeds start at
zero. Question metadata with `singleVariant: true` always uses seed zero.

For automated runs, see {doc}`use-in-ci`. For PrairieLearn revision selection and
configuration, see {doc}`runtime` and {doc}`configuration`.
