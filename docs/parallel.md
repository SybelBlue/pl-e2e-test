# Parallel runs

## Local parallel runs

Run multiple shards in one machine or CI job, with six concurrent processes by default:

```sh
uv run pl-e2e-test parallel run --shard-count 6 \
  --question-path questions --fuzz-seeds

uv run pl-e2e-test parallel diff --shard-count 6 --junitxml results.xml \
  --base main --fuzz-seed 42
```

Native options go after `parallel run` or `parallel diff` and before an optional `--`;
only pytest arguments follow that boundary. Normal runs remain deterministic. For
`--fuzz-seeds` and diff runs, the launcher generates one shared master seed unless
`--fuzz-seed` is supplied, and prints a command for replaying the run without sharding.

Each shard runs in a separate Python process using the current environment and
working directory. Terminals show aggregate progress; redirected output uses stable
start and summary lines. All shards finish before reports are merged, even when a test
fails. Raw child output is shown only when a launch or internal failure cannot produce
a usable report.
Interrupting the launcher stops and reaps its children.

Intermediate reports are temporary. Pass the launcher's `--junitxml` option to retain
merged JUnit output. Forwarded `--shard`, `--shard-report`, `--junitxml`, and
`--junit-xml` options are rejected because the launcher manages those outputs.
Choose the course with the working directory, or `course_root` in the Python API.

The same orchestration is available to Python callers:

```python
from pl_e2e_test import run_parallel

status = run_parallel(
    ["--question-path", "questions", "--fuzz-seeds"],
    command="run",
    shard_count=6,
    course_root="/path/to/course",
    junitxml="results.xml",
)
```

`run_parallel` returns an integer exit status, including 130 on interruption.
Relative JUnit paths are resolved against the course root. With `junitxml=None`,
merged output is temporary. Invalid launcher settings raise `ValueError`.

Courses using `scripts/run_e2e_shards.py` can replace its invocation with
`pl-e2e-test parallel run`, move `--fuzz-seed` into the native arguments, and explicitly
pass `--fuzz-seeds` for full-suite runs to preserve the script's fuzzing behavior.
For example:

```make
test-e2e-sharded:
	uv run --active pl-e2e-test parallel run --shard-count "$(E2E_SHARD_COUNT)" \
		$(E2E_TEST_ARGS) $(E2E_PRAIRIELEARN_ARG) --fuzz-seeds $(E2E_FUZZ_SEED_ARG) -- $(PYTEST_ARGS)

test-e2e-fuzz-sharded:
	uv run --active pl-e2e-test parallel diff --shard-count "$(E2E_SHARD_COUNT)" \
		--base "$(E2E_DIFF_BASE)" --head "$(E2E_DIFF_HEAD)" \
		--seed-count "$(E2E_FUZZ_SEED_COUNT)" $(E2E_FUZZ_SEED_ARG) $(E2E_PRAIRIELEARN_ARG) -- $(PYTEST_ARGS)
```

## CI sharding

Use `--shard INDEX/COUNT` to divide the selected question variants between parallel
jobs. The index is one-based. All selected lifecycle checks for one question and seed
stay together, and variants are assigned round-robin so shard sizes differ by at most
one. Pytest filters such as `-m` and `-k` are applied before sharding.

Add `--shard-report PATH` to write a mergeable result blob. Every shard must use the
same checkout and arguments. Sharded fuzz runs must also use one explicit shared
`--fuzz-seed`; automatic random fuzz seeds are rejected. After downloading all blobs,
merge them into a combined terminal summary and JUnit report:

```sh
uv run pl-e2e-test reports e2e-reports \
  --junitxml pl-e2e-results.xml
```

The merger rejects missing or duplicate shards, mismatched test collections, mixed
fuzz seeds, corrupt reports, and tests left unexecuted by interruption or `-x`.
It exits unsuccessfully when the aggregate suite failed or was incomplete.

For example, a course can use this GitHub Actions matrix:

```yaml
jobs:
  e2e:
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        shard: [1, 2, 3, 4]
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v9
        with:
          enable-cache: true
      - run: uv python install && uv sync --locked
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
        uses: actions/upload-artifact@v4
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
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v9
      - run: uv python install && uv sync --locked
      - uses: actions/download-artifact@v4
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
        uses: actions/upload-artifact@v4
        with:
          name: pl-e2e-results
          path: pl-e2e-results.xml
          if-no-files-found: warn
```
