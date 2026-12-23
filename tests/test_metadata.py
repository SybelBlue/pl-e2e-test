from __future__ import annotations

import json
from pathlib import Path

import pytest

from pl_e2e_test import metadata
from pl_e2e_test.errors import HarnessError
from pl_e2e_test.metadata import load_json, validate_question_metadata
from pl_e2e_test.runtime import PrairieLearnIdentity, RuntimeContext


@pytest.mark.parametrize("invalid", ["{", '{"value": NaN}', "[] trailing"])
def test_json_loading_is_strict(tmp_path: Path, invalid: str) -> None:
    path = tmp_path / "info.json"
    path.write_text(invalid, encoding="utf-8")
    with pytest.raises(HarnessError, match="invalid JSON"):
        load_json(path)


def test_info_json_is_validated_against_course_schema(tmp_path: Path) -> None:
    schemas = tmp_path / ".prairielearn" / "schemas"
    schemas.mkdir(parents=True)
    (schemas / "infoQuestion.json").write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"type": {"const": "v3"}},
                "required": ["type"],
            }
        ),
        encoding="utf-8",
    )
    path = tmp_path / "info.json"
    path.write_text('{"type":"v2"}', encoding="utf-8")

    with pytest.raises(HarnessError, match="metadata schema validation failed"):
        validate_question_metadata(path, tmp_path)

    path.write_text('{"type":"v3"}', encoding="utf-8")
    assert validate_question_metadata(path, tmp_path) == {"type": "v3"}


def test_missing_course_schema_uses_selected_runtime_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "runtime"
    schema = runtime_root / "src/schemas/schemas/infoQuestion.json"
    schema.parent.mkdir(parents=True)
    schema.write_text('{"type":"object","required":["type"]}')
    context = RuntimeContext(
        PrairieLearnIdentity("https://example.test/pl.git", "release", "a" * 40),
        runtime_root,
        None,
    )
    monkeypatch.setattr(metadata, "active_runtime", lambda: context)
    info_path = tmp_path / "info.json"
    info_path.write_text('{"type":"v3"}')

    assert validate_question_metadata(info_path, tmp_path) == {"type": "v3"}
    info_path.write_text("{}")
    with pytest.raises(HarnessError, match="metadata schema validation failed"):
        validate_question_metadata(info_path, tmp_path)

    course_schema = tmp_path / ".prairielearn/schemas/infoQuestion.json"
    course_schema.parent.mkdir(parents=True)
    course_schema.write_text("{}")
    assert validate_question_metadata(info_path, tmp_path) == {}
    course_schema.write_text("{")
    with pytest.raises(HarnessError, match="invalid JSON") as exc:
        validate_question_metadata(info_path, tmp_path)
    assert str(course_schema) in str(exc.value)


def test_missing_question_schema_has_actionable_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(metadata, "active_runtime", lambda: None)
    info_path = tmp_path / "info.json"
    info_path.write_text('{"type":"v3"}')

    with pytest.raises(
        HarnessError, match="Question metadata schema is missing"
    ) as exc:
        validate_question_metadata(info_path, tmp_path)
    assert ".prairielearn/schemas/infoQuestion.json" in str(exc.value)


def test_broken_course_schema_link_does_not_use_runtime_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "runtime"
    fallback = runtime_root / "src/schemas/schemas/infoQuestion.json"
    fallback.parent.mkdir(parents=True)
    fallback.write_text("{}")
    context = RuntimeContext(
        PrairieLearnIdentity("https://example.test/pl.git", "latest", "a" * 40),
        runtime_root,
        None,
    )
    monkeypatch.setattr(metadata, "active_runtime", lambda: context)
    course_schema = tmp_path / ".prairielearn/schemas/infoQuestion.json"
    course_schema.parent.mkdir(parents=True)
    course_schema.symlink_to("missing.json")
    info_path = tmp_path / "info.json"
    info_path.write_text('{"type":"v3"}')

    metadata.ensure_question_schema(tmp_path, context)
    with pytest.raises(HarnessError, match="invalid JSON") as exc:
        validate_question_metadata(info_path, tmp_path)
    assert str(course_schema) in str(exc.value)


def test_schema_is_materialized_into_active_runtime_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "hand-set-runtime"
    context = RuntimeContext(
        PrairieLearnIdentity("https://example.test/pl.git", "latest", "a" * 40),
        runtime_root,
        None,
    )
    monkeypatch.setattr(metadata, "active_runtime", lambda: context)

    class CapturingRepository:
        def __init__(self, source: object) -> None:
            del source

        def materialize_question_schema(
            self, clone_path: Path | None = None, *, runtime_root: Path | None = None
        ) -> Path:
            assert clone_path is None
            assert runtime_root == context.root
            schema = context.question_schema_path
            schema.parent.mkdir(parents=True)
            schema.write_text("{}")
            return schema

    monkeypatch.setattr(metadata, "PrairieLearnRepository", CapturingRepository)
    metadata.ensure_question_schema(tmp_path, context)
    info_path = tmp_path / "info.json"
    info_path.write_text('{"type":"v3"}')

    assert validate_question_metadata(info_path, tmp_path) == {"type": "v3"}
