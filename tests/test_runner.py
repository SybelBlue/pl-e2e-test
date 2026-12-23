from __future__ import annotations

from pathlib import Path

import pytest

from pl_e2e_test import metadata, runner
from pl_e2e_test.errors import HarnessError


def _question_with_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    question = tmp_path / "questions/example"
    question.mkdir(parents=True)
    (question / "info.json").write_text('{"type":"v3"}')
    runtime = tmp_path / "runtime"
    (runtime / "python").mkdir(parents=True)
    (runtime / "python/pyproject.toml").write_text("[project]\n")
    (runtime / "elements").mkdir()
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(runtime))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/pl.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)
    monkeypatch.delenv("PL_E2E_RUNTIME_SOURCE_PATH", raising=False)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")


def _block_schema_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingRepository:
        def __init__(self, source: object) -> None:
            del source

        def materialize_question_schema(
            self, clone_path: Path | None = None, *, runtime_root: Path | None = None
        ) -> Path:
            del clone_path, runtime_root
            raise HarnessError("schema fetch blocked")

    monkeypatch.setattr(metadata, "PrairieLearnRepository", FailingRepository)


def test_collect_only_does_not_fetch_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _question_with_runtime(tmp_path, monkeypatch)
    _block_schema_fetch(monkeypatch)

    assert (
        runner.run_tests(
            ["--question-path", "questions/example"],
            pytest_args=["--collect-only"],
            course_root=tmp_path,
        )
        == 0
    )


@pytest.mark.parametrize("source", ["pytest_args", "environment"])
def test_effective_pytest_question_path_triggers_single_startup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
) -> None:
    _question_with_runtime(tmp_path, monkeypatch)
    _block_schema_fetch(monkeypatch)
    pytest_args = ["--question-path", "questions/example"]
    if source == "environment":
        monkeypatch.setenv("PYTEST_ADDOPTS", "--question-path questions/example")
        pytest_args = []

    assert runner.run_tests([], pytest_args=pytest_args, course_root=tmp_path) == 4
    error = capsys.readouterr().err
    assert error.count("Question metadata schema is missing") == 1
    assert ".prairielearn/schemas/infoQuestion.json" in error
    assert "schema fetch blocked" in error
