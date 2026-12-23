from __future__ import annotations

from pathlib import Path

import pytest

from pl_e2e_test import runner
from pl_e2e_test.errors import HarnessError
from pl_e2e_test.runtime import PrairieLearnIdentity, RuntimeContext


def _runtime(root: Path) -> RuntimeContext:
    return RuntimeContext(
        PrairieLearnIdentity("https://example.test/pl.git", "release", "a" * 40),
        root,
        None,
    )


def test_schema_preflight_does_no_git_work_for_course_or_cached_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime(tmp_path / "runtime")
    monkeypatch.setattr(
        runner, "active_runtime", lambda: pytest.fail("runtime should not be used")
    )
    runner._ensure_question_schema([], tmp_path)
    monkeypatch.setattr(runner, "active_runtime", lambda: runtime)

    def unexpected_repository(*args: object, **kwargs: object) -> None:
        del args, kwargs
        pytest.fail("schema cache should not be accessed")

    monkeypatch.setattr(runner, "PrairieLearnRepository", unexpected_repository)
    course_schema = tmp_path / ".prairielearn/schemas/infoQuestion.json"
    course_schema.parent.mkdir(parents=True)
    course_schema.write_text("{}")
    runner._ensure_question_schema(["--question-path", "questions"], tmp_path)

    course_schema.unlink()
    runtime.question_schema_path.parent.mkdir(parents=True)
    runtime.question_schema_path.write_text("{}")
    runner._ensure_question_schema(["--question-path", "questions"], tmp_path)


def test_schema_preflight_failure_is_single_actionable_startup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime = _runtime(tmp_path / "runtime")
    monkeypatch.setattr(runner, "active_runtime", lambda: runtime)
    monkeypatch.setattr(runner, "bootstrap_command", lambda *args, **kwargs: None)

    class MissingSchemaRepository:
        def __init__(self, source: object) -> None:
            del source

        def materialize_question_schema(self, clone_path: Path | None = None) -> Path:
            del clone_path
            raise HarnessError("selected revision has no infoQuestion.json")

    monkeypatch.setattr(runner, "PrairieLearnRepository", MissingSchemaRepository)

    assert runner.run_tests(["--question-path", "questions"], course_root=tmp_path) == 4
    error = capsys.readouterr().err
    assert error.count("Question metadata schema is missing") == 1
    assert ".prairielearn/schemas/infoQuestion.json" in error
    assert runtime.identity.commit in error
    assert "selected revision has no infoQuestion.json" in error


def test_schema_preflight_uses_explicit_course_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    schema = other / ".prairielearn/schemas/infoQuestion.json"
    schema.parent.mkdir(parents=True)
    schema.write_text("{}")
    monkeypatch.setattr(
        runner, "active_runtime", lambda: pytest.fail("runtime should not be used")
    )

    runner._ensure_question_schema(
        ["--course-root", str(other), "--question-path=questions"], tmp_path
    )
