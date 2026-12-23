# pl-e2e-test

`pl-e2e-test` fuzzes PrairieLearn v3 questions through their real Python
generate, prepare, render, parse, grade, test, and file phases. It was extracted
from the `pl-oer-lv102` course so that courses can install one uv-managed tool
instead of copying the harness and its support scripts.

The package installs the reusable `prairielearn_e2e` Python API and a single
`pl-e2e-test` command:

- `pl-e2e-test run` runs the installed lifecycle pytest suite.
- `pl-e2e-test diff` fuzzes questions selected from a Git diff.
- `pl-e2e-test watch` compares fixed question seeds with a live refactor baseline.
- `pl-e2e-test parallel run` and `parallel diff` run local shards and merge them.
- `pl-e2e-test add-seed` records a failing concrete variant seed.
- `pl-e2e-test reports` merges parallel shard results into terminal and JUnit reports.
- `pl-e2e-test instances` shows configured, installed, cached, and local PrairieLearn
  revisions.
- `pl-e2e-test version [REVISION]` reads or updates the configured PrairieLearn revision.
- `pl-e2e-test cache clean` clears the managed PrairieLearn instance cache.
- `pl-e2e-test --version` prints the installed CLI version.
- `pl-e2e-test help [COMMAND...]` prints top-level or nested command help. A bare
  invocation also prints top-level help.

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

The installed suite exposes separate `generate`, `prepare`, `references`, `render`,
and `grade` pytest markers. Put pytest selection and execution arguments after `--`:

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

### Refactor watch mode

Run a session-scoped baseline, then rerun the same seeds when course files change:

```sh
uv run pl-e2e-test watch --seed-count 10
uv run pl-e2e-test watch \
  --question-path questions/chapter \
  --watch 'questions/chapter/**' \
  --watch 'serverFilesCourse/**' \
  --jobs 4 --no-ignore-whitespace
```

Watch mode records generated and prepared `params` and `correct_answers`, plus the
rendered question and answer panels. It includes saved regression seeds and honors
`singleVariant`. The randomly chosen master seed is printed and kept fixed for the
session; supply `--fuzz-seed` to choose it yourself. A successful seed becomes a
baseline. A seed that initially fails remains visibly unbaselined until it succeeds.
Later changes to a baseline value are reported by question and seed, with JSON field
paths and before/after HTML diffs.

By default, watch mode observes the course tree, excluding Git-ignored files,
`diffignore` matches, and local tool caches. Repeat `--watch` with course-relative
globs to limit which edits trigger checks. An edit within a question reruns that
question; a relevant edit outside `questions/` reruns every selected question.
Whitespace-only formatting between HTML tags is ignored by default. Use
`--no-ignore-whitespace` to compare rendered HTML exactly. Data string whitespace
and preformatted HTML content are always compared exactly.

On a terminal, the dashboard shows aggregate progress and a list of shifted or
failed seeds. Use `d` for the selected diff, `r` to rerun all, `b` to replace the
baseline after confirmation, and `q` to quit. Redirected output prints one summary
per batch; `--exit-on-drift` exits with status 1 on the first shifted or failed
batch. The equivalent module entry point is
`python -m prairielearn_e2e.watch`.

### Local parallel runs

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
from prairielearn_e2e import run_parallel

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

### CI sharding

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

The course must provide `.prairielearn/schemas/infoQuestion.json`. The harness checks
question metadata against that schema and resolves the configured PrairieLearn version
before each run. The default, `latest`, resolves the Git source's remote `HEAD`; a full
commit, branch, or unambiguous tag can be selected instead. Moving selectors require
network access and never silently fall back to stale cache state.

The selected revision's Python package and core elements are always used together. The
harness keeps a blob-filtered bare repository in the platform-standard user cache and
hydrates only `apps/prairielearn/python` and `apps/prairielearn/elements`. It launches
the selected Python package through a frozen uv overlay, without changing the course's
`pyproject.toml`, `uv.lock`, or virtual environment. A previously hydrated exact commit
can be reused offline when its uv dependencies are also cached.

To use an existing PrairieLearn worktree or bare repository instead, pass
`--prairielearn-path /path/to/PrairieLearn`. The repository must already contain the
selected revision. An explicit path is authoritative: the harness resolves selectors
against its local refs, does not fetch into it, and does not fall back to the managed
cache. For a local repository, `latest` means its current `HEAD`.

Inspect available revisions without contacting remotes:

```sh
uv run pl-e2e-test instances
```

Add `--refresh` to resolve the configured moving selector and verify remote access.
The table distinguishes fully hydrated runtime revisions from legacy element-only cache
entries. Standard cache environment settings such as `XDG_CACHE_HOME` can relocate the
managed cache; CI systems can persist that directory between runs if desired.
Cache use refreshes each repository or hydrated runtime's last-use timestamp. Whenever
the managed cache is used, unlocked items that have been idle for more than 30 days are
removed automatically across all configured PrairieLearn sources.

Read the effective configured selector without resolving it or contacting the network:

```sh
uv run pl-e2e-test version
```

Set `tool.pl-e2e-test.prairielearnVersion` in an existing `pyproject.toml` to a full
commit or verified PrairieLearn release tag with:

```sh
uv run pl-e2e-test version 3.2.0
```

Release tags are verified against the configured PrairieLearn Git source before the
file is changed. Use `--config PATH` to update another existing TOML file. Comments and
unrelated formatting are preserved, and a missing file is not created.

Remove all managed bare repositories and hydrated runtime revisions with:

```sh
uv run pl-e2e-test cache clean
```

The next test run fetches and hydrates its selected PrairieLearn revision again.

### Harness configuration

Selector settings are read automatically from the course's `pyproject.toml`:

```toml
[tool.pl-e2e-test]
prairielearnVersion = "latest"
elementSolutionSelectors = ["pl-sketch"]
nonGradableSelectors = ['pl-sketch[read-only="true"]', 'pl-sketch[read-only="1"]']
```

These are the defaults. Omitting `prairielearnVersion` is equivalent to `"latest"`.
Use a full commit for reproducible or offline runs, or a branch/tag when a named moving
target is intentional. `--prairielearn-version SELECTOR` overrides the TOML value for
one invocation, and replay commands always print the resolved full commit.

`elementSolutionSelectors` identifies elements that provide
solutions without a `correct_answers` entry. It only relaxes that entry requirement;
it does not generate a test submission. `nonGradableSelectors` excludes display-only
answers from grading checks. Each supplied list replaces its default; omitted settings
keep their defaults, and `[]` disables a list.

Use `--config path/to/settings.toml` to select another TOML file with the same
`[tool.pl-e2e-test]` table. This works with `run`, `diff`, `parallel run`, and
`parallel diff`. Explicit paths are relative to the working directory.

### Element reference scope

The `references` case runs for every selected seed, including manual-grading
questions. After generate and prepare, it checks element tags in the rendered
question and answer (when enabled) panels. The `grade` case checks the submission
panel after grading a real submission. The selected PrairieLearn runtime processes
registered elements and their children first. Remaining `pl-*` and other hyphenated
tags are reported unless they have a named exception. Ordinary HTML, standard
MathML and SVG tags, comments, and script text are ignored. This check does not
run grading, so a branch that requires a particular submitted answer is checked
only if one of these contexts produces it.

The selected runtime validates static files that its elements open during prepare
or render. The harness also checks local client-file URLs in rendered panels
against the current question and course directories. The `grade` case does the
same for its tested submission panel after submission data is available. These
checks follow the selected runtime's file attributes and directory rules rather
than a built-in element list maintained by the harness. The URL scan covers
`src`, `href`, `poster`, and `<object data>`; it does not parse `srcset` or CSS
`url()` values.

For generated-file URLs in the rendered question or answer panel,
including URLs from elements inside a `pl-template`, `references` requests each
file with that seed's variant data and requires nonempty content. The `grade`
case does the same for URLs in its tested submission panel, using the
graded submission data.
`file(data)` may return text, bytes, or a file-like object. A filename without a
handler, or one for which the handler returns no data, fails with the seed,
panel, and filename. Image format validation is outside this check. During
grading, file data produced for a name absent from the rendered panels produces
a warning instead of failing the case. A hook error while probing an unreferenced
name also warns; harness contract violations still fail grading.
`skip_methods.references` also skips
submission-panel reference checks during grading.

Allow intentional browser-only custom tags with a reason in the course config:

```toml
[tool.pl-e2e-test.allowedUnregisteredElements]
"x-browser-widget" = "Rendered by the course's client-side script"
```

The same exception can be added for one question in `.question-e2e.json` under
`allowed_unregistered_elements`. Both maps use exact lowercase tag names; the
question map adds to the course map and its reason wins for a duplicate name.
Use `-- -m references` to run just this case or `-- -m "not references"` to
exclude it for one invocation.

### Lifecycle JSON boundary

PrairieLearn crosses a JSON boundary after processing the elements in a lifecycle phase
and again after calling the question's `server.py` hook. The harness mirrors those
boundaries. It first checks the in-process result for legal field mutations, then
serializes and deserializes `data`; the normalized result is what the next hook or phase
receives.

This accepts the same Python values as PrairieLearn's JSON encoder rather than requiring
literal JSON-domain Python types. For example, tuples normalize to arrays (Python lists),
and supported non-string object keys such as numeric drawing IDs normalize to strings.
This conversion can be lossy: if two keys normalize to the same string, the last key in
serialized order wins, matching PrairieLearn's boundary. Unsupported objects, non-finite
floats, and integers outside JavaScript's safe range are rejected with the failing data
path.

### Correct submissions for custom elements

The grade check uses PrairieLearn's `test` lifecycle to obtain a deterministic correct
submission. PrairieLearn first calls `test(element_html, data)` on the elements in the
question, then the harness calls `test(data)` in the question's `server.py`. A reusable
course element should normally implement the element hook. The question hook can fill
in a submission when the correct state is question-specific or when a custom element
does not provide one itself.

For every gradable `answers-name`, the correct test case must provide:

- a non-null value in `data["raw_submitted_answers"]` under the answer name, or one or
  more compound input keys prefixed with `answers-name-` or `answers-name.`; and
- `data["partial_scores"][answers_name]["score"] = 1`.

Raw values must survive PrairieLearn's JSON boundary and have the same browser transport
shape that the element's `parse` hook expects. Structured widgets commonly serialize
their state as a JSON string. The hook must derive its output only from deterministic
variant state such as `params` and `correct_answers`, mutate `data` in place, and return
`None`. The normal phase mutation checks and JSON-boundary normalization still apply.

For example, a question can supply the correct state for a drag-and-drop element with:

```python
import json


def test(data):
    if data["test_type"] != "correct":
        return

    answers_name = "ordering"
    state = {
        "solution": data["params"]["correct_order"],
        "starter": [],
    }
    data["raw_submitted_answers"][answers_name] = json.dumps(state)
    data["partial_scores"][answers_name] = {"score": 1}
```

Compound elements keep the declared answer name as their grading identity while using
namespaced child fields for browser inputs. Hyphen and dot namespace boundaries are
supported. For example, an element with `answers-name="match"` may test and parse
`match-dropdown-0` and `match-dropdown-1`, while `answers-name="average"` may use
`average.main`. The element stores its score under the declared answer name and does not
need to invent a direct raw value for it. After parsing, every raw field associated with
a declared gradable answer must either remain non-null under its child key or produce a
non-null value under its declared parent answer. This also supports elements that
normalize `answer-input` into `answer`. Unassociated transport fields from file-producing
elements may instead be consumed into `submitted_answers["_files"]`; they are not answer
parse-coverage obligations.

This contract keeps element-specific synthesis with the element or question that owns
the data. PrairieLearn's tuple-based `pl-matching` state normalizes to arrays at the JSON
boundary, and its existing namespaced test fields require no harness adapter. A question
using `pl-sketch` without an element-owned solution can supply its deterministic
`answers-name-sketchresponse-submission` payload in `server.py`. A course-owned
drag-and-drop element such as `pl-faded-parsons` can implement one reusable element
test hook that serializes its prepared correct tray and blank state.

### Question-local configuration

Store saved concrete seeds, narrow phase skips, and expected upstream errors in
`.question-e2e.json` beside the question's `info.json`:

```json
{
  "regression_seeds": [1843927501],
  "allowed_unregistered_elements": {
    "x-local-widget": "Rendered by this question's client-side script"
  },
  "skip_methods": {
    "grade": "Temporarily blocked by an upstream issue"
  },
  "expected_errors": {
    "render": [
      {
        "match": "^render: known upstream failure$",
        "reason": "https://github.com/PrairieLearn/PrairieLearn/issues/12345"
      }
    ]
  }
}
```

Saved regression seeds run before newly generated seeds. Skips require a nonempty
reason and may name only `generate`, `prepare`, `references`, `render`, or `grade`. Manual-grading
questions automatically classify only the grade check as `MANUAL`; it remains a
non-failing skip rather than a passed lifecycle check.

Prefer `expected_errors` to a skip when the lifecycle can run far enough to expose a
known upstream defect. Each rule requires a human-readable reason or issue URL and
exactly one matcher: either `type`, containing a fully qualified exception type, or
`match`, containing a Python regular expression searched against the exception message.
A matching exception is reported as `XFAIL`; a different exception fails normally,
while seeds that do not raise an exception pass normally. A method may not be both
skipped and expected to fail.

The `references` case also honors `generate`, `prepare`, and `render` skips. When one of those
phases raises a configured expected error, `references` reports the same `XFAIL` and
records it under the original method. A reference validation error still fails unless
it has its own `references` expected-error rule.

Rules under one method are alternatives. At least one rule must match across the selected
seeds for that question and method, or an otherwise-successful run fails an audit asking
you to remove or update the stale expectation. Parallel runs perform this audit after
merging all shards. Because one upstream error can prevent later code from running,
obsolete individual alternatives cannot be detected while another alternative still
matches.

Record the concrete seed shown in a failing pytest case with:

```sh
uv run pl-e2e-test add-seed \
  questions/chapter/example 1843927501
```

The command atomically creates or updates `.question-e2e.json`, preserves other
settings, and sorts and deduplicates the seed list.

## Diff-based fuzzing

The diff runner tests changed question directories. A non-ignored changed file outside
`questions/` selects every question:

```sh
uv run pl-e2e-test diff \
  --base origin/main \
  --head HEAD \
  --seed-count 10
```

Configure optional repository-relative ignore rules in the course's `pyproject.toml`:

```toml
[tool.pl-e2e-test]
diffignore = [
  ".github",
  "README.md",
  "*lock.yaml",
]
```

Rules use Git's native ignore syntax and are evaluated in order, so later rules may
negate earlier ones with `!`. A missing `pyproject.toml`, tool table, or `diffignore`
entry means that no paths are ignored. Additional pytest arguments must follow `--`.

To migrate from `.question-e2e.diffignore`, copy its non-comment rules into the
`diffignore` array. The former file and `--e2ediffignore` option are no longer used.

In pull-request CI, fetch the base commit before running the command and pass the
appropriate base and head SHAs. Set `--fuzz-seed` to replay a reported run.
`pl-e2e-test diff` accepts the same `--shard` and `--shard-report` options. If a diff
selects no questions, it writes a successful empty shard report so the merge job can
still verify that every matrix job completed.

## Python API

The original API remains available:

```python
from prairielearn_e2e import PrairieLearnBackend, QuestionCase, QuestionHarness
```

`QuestionHarness.run_generate`, `run_prepare`, `run_render`, and `run_grade` execute
increasingly complete portions of the lifecycle. `run_variant` remains an alias for
the complete grade path.

Pass `config=load_config(course_root=course_root)` to `QuestionHarness` to load the
course's TOML settings, or `config=load_config("settings.toml")` for an explicit file.
`load_config` and `HarnessConfig` are exported from `prairielearn_e2e`. Omitting
`config` uses the built-in defaults.

The command-line runner and high-level `run_parallel` API perform version resolution
and uv bootstrapping. Manually constructed `PrairieLearnBackend` and `QuestionHarness`
objects continue to use the PrairieLearn package already loaded by their interpreter.

## Development

This project uses uv 0.9 or newer:

```sh
make install
make test
make format
make smoke-dist
```

`make test` runs pytest, Pyright, Ruff linting, and Ruff's formatting check.
`make smoke-dist` builds both distribution formats, installs each without dependencies
into an isolated target, and imports it using the locked development dependencies.

## Publishing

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

If the release tag exists but trusted publishing needs to be dispatched again, run
`make publish-pypi`. This validates that the tag matches the current version and is
reachable from `origin/main`, then dispatches and watches a new workflow run.

### Local self-hosted GitHub runner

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
