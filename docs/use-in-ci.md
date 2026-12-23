# Use in CI

Start with the course setup in {doc}`getting-started` and commit its `uv.lock`.
These examples run from the course repository root. A failed lifecycle check makes
the CI job fail. For repeatable runs across days, pin a full PrairieLearn commit
with `tool.pl-e2e-test.prairielearnVersion` as described in {doc}`runtime`; the
course lockfile alone does not pin the runtime selected by the harness.

## One GitHub Actions job

Add a workflow such as `.github/workflows/question-e2e.yml` to the course repository:

```yaml
name: Question e2e

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  e2e:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@v9
        with:
          enable-cache: true
      - name: Install dependencies
        run: |
          uv python install 3.13
          uv sync --locked --python 3.13
      - name: Run question tests
        run: |
          uv run pl-e2e-test run \
            --question-path questions \
            --seed-count 3 \
            --fuzz-seed "${{ github.run_id }}" \
            -- --junitxml=pl-e2e-results.xml
      - name: Upload JUnit report
        if: ${{ always() }}
        uses: actions/upload-artifact@v7
        with:
          name: pl-e2e-results
          path: pl-e2e-results.xml
          if-no-files-found: warn
```

`github.run_id` supplies a reproducible master seed for that workflow run. Copy the
seed and resolved PrairieLearn commit from a failed run to replay it locally with
`--fuzz-seed` and `--prairielearn-version`. For pull requests that should test only
changed questions, use {doc}`diff` and fetch the base commit before running it.

## Shard across CI jobs

Use `--shard INDEX/COUNT` to divide selected question variants among jobs. The index
is one-based. All lifecycle checks for a question and seed stay together, and
variants are assigned round-robin. Pytest filters such as `-m` and `-k` apply before
sharding.

Each job writes a mergeable blob with `--shard-report`. All jobs must use the same
checkout, selection arguments, and explicit `--fuzz-seed`; automatic random seeds
are rejected for sharded fuzz runs. Download every blob, then merge them into one
terminal summary and JUnit report:

```sh
uv run pl-e2e-test reports e2e-reports \
  --junitxml pl-e2e-results.xml
```

The merger fails for missing or duplicate shards, mismatched collections or seeds,
corrupt reports, and tests left unexecuted by interruption or `-x`. It also exits
unsuccessfully when the combined suite failed.

Replace the single-job example with this matrix workflow when the suite needs more
CI capacity:

```yaml
name: Sharded question e2e

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  e2e:
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        shard: [1, 2, 3, 4]
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@v9
        with:
          enable-cache: true
      - name: Install dependencies
        run: |
          uv python install 3.13
          uv sync --locked --python 3.13
      - name: Run shard
        run: |
          uv run pl-e2e-test run \
            --question-path questions \
            --seed-count 10 \
            --fuzz-seed "${{ github.run_id }}" \
            --shard "${{ matrix.shard }}/4" \
            --shard-report "e2e-reports/shard-${{ matrix.shard }}.pl-e2e-report.json"
      - name: Upload shard report
        if: ${{ !cancelled() }}
        uses: actions/upload-artifact@v7
        with:
          name: e2e-report-${{ matrix.shard }}
          path: e2e-reports/
          if-no-files-found: error
          retention-days: 1

  e2e-report:
    if: ${{ !cancelled() }}
    needs: e2e
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@v9
      - name: Install dependencies
        run: |
          uv python install 3.13
          uv sync --locked --python 3.13
      - uses: actions/download-artifact@v8
        with:
          pattern: e2e-report-*
          path: e2e-reports
          merge-multiple: true
      - name: Merge reports
        run: |
          uv run pl-e2e-test reports e2e-reports \
            --junitxml pl-e2e-results.xml
      - name: Upload merged JUnit report
        if: ${{ always() }}
        uses: actions/upload-artifact@v7
        with:
          name: pl-e2e-results
          path: pl-e2e-results.xml
          if-no-files-found: warn
```

For concurrent processes within a single CI job, see {doc}`parallel`.
