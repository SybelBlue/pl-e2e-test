from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass
from typing import Any, Literal

from prairielearn.internal.zygote_utils import assert_all_integers_within_limits

from .errors import HarnessError

type Phase = Literal["generate", "prepare", "render", "parse", "grade", "test", "file"]


@dataclass(frozen=True, slots=True)
class Field:
    kind: Literal["dict", "integer", "number", "string", "boolean"]


BASE_FIELDS = {
    "params": Field("dict"),
    "correct_answers": Field("dict"),
    "variant_seed": Field("integer"),
    "options": Field("dict"),
    "preferences": Field("dict"),
}

PHASE_FIELDS: dict[Phase, dict[str, Field]] = {
    "generate": BASE_FIELDS,
    "prepare": {**BASE_FIELDS, "answers_names": Field("dict")},
    "render": {
        **BASE_FIELDS,
        "submitted_answers": Field("dict"),
        "format_errors": Field("dict"),
        "raw_submitted_answers": Field("dict"),
        "partial_scores": Field("dict"),
        "score": Field("number"),
        "feedback": Field("dict"),
        "editable": Field("boolean"),
        "manual_grading": Field("boolean"),
        "ai_grading": Field("boolean"),
        "panel": Field("string"),
        "correct_answer_shown": Field("boolean"),
        "num_valid_submissions": Field("integer"),
    },
    "parse": {
        **BASE_FIELDS,
        "submitted_answers": Field("dict"),
        "format_errors": Field("dict"),
        "raw_submitted_answers": Field("dict"),
        "feedback": Field("dict"),
        "gradable": Field("boolean"),
    },
    "grade": {
        **BASE_FIELDS,
        "submitted_answers": Field("dict"),
        "format_errors": Field("dict"),
        "raw_submitted_answers": Field("dict"),
        "partial_scores": Field("dict"),
        "score": Field("number"),
        "feedback": Field("dict"),
        "gradable": Field("boolean"),
    },
    "test": {
        **BASE_FIELDS,
        "format_errors": Field("dict"),
        "raw_submitted_answers": Field("dict"),
        "partial_scores": Field("dict"),
        "score": Field("number"),
        "feedback": Field("dict"),
        "gradable": Field("boolean"),
        "test_type": Field("string"),
    },
    "file": {
        **BASE_FIELDS,
        "submitted_answers": Field("dict"),
        "format_errors": Field("dict"),
        "raw_submitted_answers": Field("dict"),
        "partial_scores": Field("dict"),
        "score": Field("number"),
        "feedback": Field("dict"),
        "num_valid_submissions": Field("integer"),
        "filename": Field("string"),
    },
}

EDITABLE_FIELDS: dict[Phase, frozenset[str]] = {
    "generate": frozenset({"params", "correct_answers"}),
    "prepare": frozenset({"params", "correct_answers", "answers_names"}),
    "render": frozenset(),
    "parse": frozenset(
        {"params", "correct_answers", "submitted_answers", "format_errors", "feedback"}
    ),
    "grade": frozenset(
        {
            "params",
            "correct_answers",
            "submitted_answers",
            "format_errors",
            "partial_scores",
            "score",
            "feedback",
        }
    ),
    "test": frozenset(
        {
            "raw_submitted_answers",
            "format_errors",
            "partial_scores",
            "score",
            "feedback",
        }
    ),
    "file": frozenset(),
}


def _valid_type(value: Any, kind: str) -> bool:
    if kind == "dict":
        return isinstance(value, dict)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    return False


def validate_shape(data: dict[str, Any], phase: Phase) -> None:
    fields = PHASE_FIELDS[phase]
    actual = set(data)
    expected = set(fields)
    if missing := expected - actual:
        raise HarnessError(
            f"{phase}: data is missing fields: {', '.join(sorted(missing))}"
        )
    if extra := actual - expected:
        raise HarnessError(
            f"{phase}: data has extra fields: {', '.join(sorted(extra))}"
        )
    for name, field in fields.items():
        if not _valid_type(data[name], field.kind):
            raise HarnessError(
                f"{phase}: data[{name!r}] must have type {field.kind}, "
                f"got {type(data[name]).__name__}"
            )


def validate_mutations(
    before: dict[str, Any], after: dict[str, Any], phase: Phase
) -> None:
    validate_shape(after, phase)
    editable = EDITABLE_FIELDS[phase]
    for name in PHASE_FIELDS[phase]:
        if name not in editable and before[name] != after[name]:
            raise HarnessError(f"{phase}: data[{name!r}] was illegally modified")


_JSON_ERRORS = (TypeError, ValueError, OverflowError, RecursionError)


def _validate_integer_limits(
    value: Any, path: str, active_containers: set[int]
) -> None:
    """Apply PrairieLearn's integer limit to every JSON-supported container."""

    if isinstance(value, int):
        try:
            assert_all_integers_within_limits(value)
        except ValueError as exc:
            raise ValueError(f"{path} contains oversized integer: {value}") from exc
        return

    if not isinstance(value, (dict, list, tuple)):
        return

    container_id = id(value)
    if container_id in active_containers:
        return
    active_containers.add(container_id)
    try:
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(key, int):
                    _validate_integer_limits(
                        key, f"{path} object key {key!r}", active_containers
                    )
                _validate_integer_limits(item, f"{path}[{key!r}]", active_containers)
        else:
            for index, item in enumerate(value):
                _validate_integer_limits(item, f"{path}[{index}]", active_containers)
    finally:
        active_containers.remove(container_id)


def _json_fails(value: Any) -> bool:
    try:
        json.dumps(value, allow_nan=False)
    except _JSON_ERRORS:
        return True
    return False


def _json_failure_path(value: Any, path: str, active_containers: set[int]) -> str:
    """Locate an encoder failure after json.dumps has already rejected the value."""

    if not isinstance(value, (dict, list, tuple)):
        return path

    container_id = id(value)
    if container_id in active_containers:
        return path
    active_containers.add(container_id)
    try:
        if isinstance(value, dict):
            for key, item in value.items():
                if _json_fails({key: None}):
                    return f"{path} object key {key!r}"
                if _json_fails(item):
                    return _json_failure_path(
                        item, f"{path}[{key!r}]", active_containers
                    )
        else:
            for index, item in enumerate(value):
                if _json_fails(item):
                    return _json_failure_path(
                        item, f"{path}[{index}]", active_containers
                    )
    finally:
        active_containers.remove(container_id)
    return path


def _javascript_round_trip(value: Any) -> Any:
    """Model JSON.parse/JSON.stringify between PrairieLearn's Python calls."""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return int(value)
    if isinstance(value, list):
        return [_javascript_round_trip(item) for item in value]
    if isinstance(value, dict):
        # JS enumerates array-index keys first, in numeric order. Other keys
        # retain their insertion order (including strings such as "01").
        def array_index(key: str) -> int | None:
            if len(key) > 10 or not key.isascii() or not key.isdecimal():
                return None
            index = int(key)
            return index if str(index) == key and index < 2**32 - 1 else None

        indices = sorted(
            (key for key in value if array_index(key) is not None),
            key=int,
        )
        others = [key for key in value if array_index(key) is None]
        return {key: _javascript_round_trip(value[key]) for key in (*indices, *others)}
    return value


def validate_serializable(data: dict[str, Any], phase: Phase) -> None:
    """Validate and normalize data at PrairieLearn's Python-to-JSON boundary."""

    try:
        _validate_integer_limits(data, "data", set())
    except ValueError as exc:
        raise HarnessError(
            f"{phase}: data is not PrairieLearn JSON serializable: {exc}"
        ) from exc

    try:
        encoded = json.dumps(data, allow_nan=False)
    except _JSON_ERRORS as exc:
        try:
            path = _json_failure_path(data, "data", set())
        except RecursionError:
            path = "data"
        raise HarnessError(
            f"{phase}: data is not PrairieLearn JSON serializable: {path}: {exc}"
        ) from exc

    try:
        normalized = json.loads(encoded)
    except _JSON_ERRORS as exc:
        raise HarnessError(
            f"{phase}: data is not PrairieLearn JSON serializable: data: {exc}"
        ) from exc
    if not isinstance(normalized, dict):
        raise HarnessError(
            f"{phase}: data is not PrairieLearn JSON serializable: "
            "data did not normalize to an object"
        )

    data.clear()
    data.update(_javascript_round_trip(normalized))


def snapshot(data: dict[str, Any], phase: Phase) -> dict[str, Any]:
    validate_shape(data, phase)
    return copy.deepcopy(data)
