# Harness and question configuration

## Harness configuration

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

## Lifecycle JSON boundary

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

## Correct submissions for custom elements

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

## Question-local configuration

Store saved concrete seeds, narrow phase skips, and expected upstream errors in
`.question-e2e.json` beside the question's `info.json`:

```json
{
  "regression_seeds": [1843927501],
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
reason and may name only `generate`, `prepare`, `render`, or `grade`. Manual-grading
questions automatically classify only the grade check as `MANUAL`; it remains a
non-failing skip rather than a passed lifecycle check.

Prefer `expected_errors` to a skip when the lifecycle can run far enough to expose a
known upstream defect. Each rule requires a human-readable reason or issue URL and
exactly one matcher: either `type`, containing a fully qualified exception type, or
`match`, containing a Python regular expression searched against the exception message.
A matching exception is reported as `XFAIL`; a different exception fails normally,
while seeds that do not raise an exception pass normally. A method may not be both
skipped and expected to fail.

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
