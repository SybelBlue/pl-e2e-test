from __future__ import annotations

import json
from pathlib import Path

import pytest

from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.metadata import load_json, validate_question_metadata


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
