from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from prairielearn_e2e.regression import _variant_seed, add_regression_seed


def _question(root: Path, name: str = "chapter/example") -> Path:
    question = root / "questions" / name
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    return question


def test_adds_and_sorts_regression_seeds(tmp_path: Path) -> None:
    question = _question(tmp_path)
    config = question / ".question-e2e.json"
    config.write_text(
        '{"skip_methods":{"grade":"Blocked"},"regression_seeds":[11]}',
        encoding="utf-8",
    )

    assert add_regression_seed(tmp_path, Path("questions/chapter/example"), 7) is True
    assert json.loads(config.read_text()) == {
        "skip_methods": {"grade": "Blocked"},
        "regression_seeds": [7, 11],
    }
    original = config.read_text()
    assert add_regression_seed(tmp_path, Path("questions/chapter/example"), 7) is False
    assert config.read_text() == original


@pytest.mark.parametrize("value", ["-1", "01", "1.5", "4294967296", "seed"])
def test_rejects_invalid_seed(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        _variant_seed(value)


def test_rejects_question_outside_questions(tmp_path: Path) -> None:
    question = tmp_path / "example"
    question.mkdir()
    (question / "info.json").write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="beneath questions"):
        add_regression_seed(tmp_path, question, 7)
