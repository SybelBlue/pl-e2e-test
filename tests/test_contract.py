from __future__ import annotations

import copy
import math

import pytest

from prairielearn_e2e.contract import (
    PHASE_FIELDS,
    Phase,
    snapshot,
    validate_mutations,
    validate_serializable,
    validate_shape,
)
from prairielearn_e2e.errors import HarnessError


def valid_data(phase: Phase) -> dict[str, object]:
    values: dict[str, object] = {
        "params": {},
        "correct_answers": {},
        "variant_seed": 0,
        "options": {},
        "preferences": {},
        "answers_names": {},
        "submitted_answers": {},
        "format_errors": {},
        "raw_submitted_answers": {},
        "partial_scores": {},
        "score": 0.0,
        "feedback": {},
        "gradable": True,
        "editable": True,
        "manual_grading": False,
        "ai_grading": False,
        "panel": "question",
        "correct_answer_shown": False,
        "num_valid_submissions": 0,
        "test_type": "correct",
        "filename": "test.txt",
    }
    return {name: copy.deepcopy(values[name]) for name in PHASE_FIELDS[phase]}


@pytest.mark.parametrize("phase", PHASE_FIELDS)
def test_all_phase_shapes_are_accepted(phase: Phase) -> None:
    validate_shape(valid_data(phase), phase)  # type: ignore[arg-type]


def test_missing_extra_and_wrong_type_are_rejected() -> None:
    missing = valid_data("generate")
    missing.pop("params")
    with pytest.raises(HarnessError, match="missing fields: params"):
        validate_shape(missing, "generate")  # type: ignore[arg-type]

    extra = valid_data("generate")
    extra["surprise"] = True
    with pytest.raises(HarnessError, match="extra fields: surprise"):
        validate_shape(extra, "generate")  # type: ignore[arg-type]

    wrong = valid_data("generate")
    wrong["variant_seed"] = True
    with pytest.raises(HarnessError, match="must have type integer"):
        validate_shape(wrong, "generate")  # type: ignore[arg-type]


def test_nested_read_only_mutation_is_rejected() -> None:
    data = valid_data("generate")
    data["options"] = {"nested": {"value": 1}}
    before = snapshot(data, "generate")  # type: ignore[arg-type]
    data["options"]["nested"]["value"] = 2  # type: ignore[index]

    with pytest.raises(HarnessError, match="options.*illegally modified"):
        validate_mutations(before, data, "generate")  # type: ignore[arg-type]


def test_editable_field_mutation_is_accepted() -> None:
    data = valid_data("parse")
    before = snapshot(data, "parse")  # type: ignore[arg-type]
    data["submitted_answers"] = {"x": 1}
    validate_mutations(before, data, "parse")  # type: ignore[arg-type]


def test_json_boundary_normalizes_nested_tuples_in_place() -> None:
    data = valid_data("generate")
    data["params"] = {"outer": ([1], [{"inner": (2, 3)}])}
    original = data

    validate_serializable(data, "generate")  # type: ignore[arg-type]

    assert data is original
    assert data["params"] == {"outer": [[1], [{"inner": [2, 3]}]]}


def test_json_boundary_applies_javascript_numbers_and_key_order() -> None:
    data = valid_data("generate")
    data["params"] = {
        "values": [3.0, {"10": 10.0, "2": 2.0, "01": 1.0, "0": -0.0}],
    }

    validate_serializable(data, "generate")  # type: ignore[arg-type]

    values = data["params"]["values"]  # type: ignore[index]
    assert isinstance(values, list)
    assert values[0] == 3 and type(values[0]) is int
    keys = values[1]
    assert isinstance(keys, dict)
    assert list(keys) == ["0", "2", "10", "01"]
    assert all(type(item) is int for item in keys.values())


def test_json_boundary_normalizes_supported_object_keys() -> None:
    data = valid_data("grade")
    data["partial_scores"] = {
        "drawing": {
            "feedback": {
                "matches": {2: "integer", 2.5: "float", True: "bool", None: "none"}
            }
        }
    }

    validate_serializable(data, "grade")  # type: ignore[arg-type]

    assert data["partial_scores"] == {
        "drawing": {
            "feedback": {
                "matches": {
                    "2": "integer",
                    "2.5": "float",
                    "true": "bool",
                    "null": "none",
                }
            }
        }
    }


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({1: "integer", "1": "string"}, "string"),
        ({"1": "string", 1: "integer"}, "integer"),
    ],
)
def test_json_boundary_key_collisions_keep_last_serialized_value(
    keys: dict[object, str], expected: str
) -> None:
    data = valid_data("generate")
    data["params"] = {"keys": keys}

    validate_serializable(data, "generate")  # type: ignore[arg-type]

    assert data["params"] == {"keys": {"1": expected}}


@pytest.mark.parametrize("value", [{1, 2}, object()])
def test_unsupported_values_report_their_path_and_leave_data_unchanged(
    value: object,
) -> None:
    data = valid_data("generate")
    data["params"] = {"nested": {"bad": value}}
    original_params = data["params"]

    with pytest.raises(
        HarnessError,
        match=r"data\['params'\]\['nested'\]\['bad'\]",
    ):
        validate_serializable(data, "generate")  # type: ignore[arg-type]

    assert data["params"] is original_params
    assert data["params"]["nested"]["bad"] is value  # type: ignore[index]


def test_unsupported_object_key_reports_its_path() -> None:
    data = valid_data("generate")
    data["params"] = {"nested": {(1, 2): "bad"}}

    with pytest.raises(
        HarnessError,
        match=r"data\['params'\]\['nested'\] object key \(1, 2\)",
    ):
        validate_serializable(data, "generate")  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_values_report_their_path(value: float) -> None:
    data = valid_data("generate")
    data["params"] = {"nested": {"bad": value}}

    with pytest.raises(
        HarnessError,
        match=r"data\['params'\]\['nested'\]\['bad'\]",
    ):
        validate_serializable(data, "generate")  # type: ignore[arg-type]


def test_safe_integer_boundaries_are_accepted_in_values_and_keys() -> None:
    safe_min = -(2**53) + 1
    safe_max = 2**53 - 1
    data = valid_data("generate")
    data["params"] = {
        "values": (safe_min, safe_max),
        "keys": {safe_min: "minimum", safe_max: "maximum"},
    }

    validate_serializable(data, "generate")  # type: ignore[arg-type]

    assert data["params"] == {
        "values": [safe_min, safe_max],
        "keys": {str(safe_min): "minimum", str(safe_max): "maximum"},
    }


@pytest.mark.parametrize(
    ("params", "path"),
    [
        ({"bad": 2**53}, r"data\['params'\]\['bad'\]"),
        ({"bad": -(2**53)}, r"data\['params'\]\['bad'\]"),
        ({"bad": (0, 2**53)}, r"data\['params'\]\['bad'\]\[1\]"),
        ({2**53: "bad"}, r"data\['params'\] object key"),
    ],
)
def test_out_of_range_integers_report_their_path(
    params: dict[object, object], path: str
) -> None:
    data = valid_data("generate")
    data["params"] = params

    with pytest.raises(HarnessError, match=path):
        validate_serializable(data, "generate")  # type: ignore[arg-type]
