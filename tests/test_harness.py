from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

from prairielearn_e2e import PrairieLearnBackend, QuestionHarness
from prairielearn_e2e.contract import Phase
from prairielearn_e2e.errors import HarnessError


class RecordingBackend:
    def __init__(self) -> None:
        self.phases: list[Phase] = []

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        self.phases.append(phase)
        return (html if phase == "render" else None), set()

    def unresolved_elements(self, html: str) -> set[str]:
        return set()


class SubmissionBackend(RecordingBackend):
    def __init__(
        self,
        *,
        correct_score: float = 1,
        incorrect_actual_score: float = 0,
        invalid_actual_key: str = "answer",
        incorrect_grade_error: bool = False,
    ) -> None:
        super().__init__()
        self.correct_score = correct_score
        self.incorrect_actual_score = incorrect_actual_score
        self.invalid_actual_key = invalid_actual_key
        self.incorrect_grade_error = incorrect_grade_error
        self.test_types: list[str] = []

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        self.phases.append(phase)
        if phase == "render":
            return html, set()
        if phase == "test":
            test_type = data["test_type"]
            self.test_types.append(test_type)
            data["raw_submitted_answers"]["answer"] = test_type
            if test_type == "correct":
                data["partial_scores"]["answer"] = {
                    "score": self.correct_score,
                    "weight": 1,
                }
            elif test_type == "incorrect":
                if self.incorrect_grade_error:
                    data["format_errors"]["late"] = "expected"
                else:
                    data["partial_scores"]["answer"] = {
                        "score": 0,
                        "weight": 1,
                    }
            else:
                data["format_errors"]["answer"] = "expected"
        elif phase == "parse":
            assert data["format_errors"] == {}
            assert data["feedback"] == {}
            assert data["gradable"] is True
            if data["raw_submitted_answers"]["answer"] == "invalid":
                data["format_errors"][self.invalid_actual_key] = "actual"
        elif phase == "grade":
            assert data["partial_scores"] == {}
            assert data["score"] == 0
            test_type = data["raw_submitted_answers"]["answer"]
            if test_type == "correct":
                score = self.correct_score
            elif self.incorrect_grade_error:
                data["format_errors"]["late"] = "actual"
                return None, set()
            else:
                score = self.incorrect_actual_score
            data["partial_scores"]["answer"] = {"score": score, "weight": 1}
        return None, set()


def _harness(tmp_path: Path) -> tuple[QuestionHarness, RecordingBackend]:
    schemas = tmp_path / ".prairielearn" / "schemas"
    schemas.mkdir(parents=True)
    (schemas / "infoQuestion.json").write_text("{}", encoding="utf-8")

    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text('{"type": "v3"}', encoding="utf-8")
    (question / "question.html").write_text("<p>Example</p>", encoding="utf-8")
    (question / "server.py").write_text(
        "def test(data):\n    raise RuntimeError('grading reached')\n",
        encoding="utf-8",
    )

    backend = RecordingBackend()
    harness = QuestionHarness(
        question,
        cast(PrairieLearnBackend, backend),
        course_root=tmp_path,
    )
    return harness, backend


def _submission_harness(tmp_path: Path, backend: SubmissionBackend) -> QuestionHarness:
    schemas = tmp_path / ".prairielearn" / "schemas"
    schemas.mkdir(parents=True)
    (schemas / "infoQuestion.json").write_text("{}", encoding="utf-8")

    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text('{"type": "v3"}', encoding="utf-8")
    (question / "question.html").write_text(
        '<div answers-name="answer"></div>', encoding="utf-8"
    )
    (question / "server.py").write_text(
        "test_calls = 0\n"
        "def generate(data):\n"
        '    data["correct_answers"]["answer"] = "correct"\n'
        "def test(data):\n"
        "    global test_calls\n"
        "    test_calls += 1\n"
        "    if test_calls != 1:\n"
        "        raise RuntimeError('submission cases shared module state')\n",
        encoding="utf-8",
    )
    return QuestionHarness(
        question,
        cast(PrairieLearnBackend, backend),
        course_root=tmp_path,
    )


@pytest.mark.parametrize(
    ("method_name", "expected_phases"),
    [
        ("run_generate", []),
        ("run_prepare", ["prepare"]),
        ("run_render", ["prepare", "render", "render"]),
    ],
)
def test_phase_checks_stop_before_grading(
    tmp_path: Path, method_name: str, expected_phases: list[Phase]
) -> None:
    harness, backend = _harness(tmp_path)

    getattr(harness, method_name)(0)

    assert backend.phases == expected_phases


def test_grade_check_reaches_grading_hooks(tmp_path: Path) -> None:
    harness, _ = _harness(tmp_path)

    with pytest.raises(RuntimeError, match="grading reached"):
        harness.run_grade(0)


def test_custom_config_applies_to_render_and_grade(tmp_path: Path) -> None:
    from prairielearn_e2e import HarnessConfig

    harness, backend = _harness(tmp_path)
    (harness.question.directory / "question.html").write_text(
        '<custom-display answers-name="display"></custom-display>'
        '<custom-input answers-name="answer"></custom-input>'
    )
    (harness.question.directory / "server.py").write_text(
        "def test(data):\n"
        '    data["raw_submitted_answers"]["answer"] = "yes"\n'
        '    data["partial_scores"]["answer"] = {"score": 1}\n'
        "def grade(data):\n"
        '    data["partial_scores"]["answer"] = {"score": 1}\n'
    )
    with pytest.raises(HarnessError, match="non-null correct answers"):
        harness.run_render(0)

    configured = QuestionHarness(
        harness.question,
        cast(PrairieLearnBackend, backend),
        config=HarnessConfig(
            element_solution_answer_selectors=("custom-input",),
            non_gradable_answer_selectors=("custom-display",),
        ),
    )
    configured.run_render(0)
    assert configured.run_grade(0).score == 1


def test_grade_runs_three_isolated_submission_cases(tmp_path: Path) -> None:
    backend = SubmissionBackend()

    result = _submission_harness(tmp_path, backend).run_grade(17)

    assert result.score == 1
    assert backend.test_types == ["correct", "incorrect", "invalid"]
    assert backend.phases == [
        "prepare",
        "render",
        "render",
        "test",
        "parse",
        "grade",
        "test",
        "parse",
        "grade",
        "test",
        "parse",
        "render",
        "file",
    ]


def test_submission_cases_restore_random_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prairielearn_e2e import harness as harness_module

    python_state = harness_module.random.getstate()
    numpy_state = harness_module.np.random.get_state()
    seed_calls: list[int] = []
    original_seed = harness_module.random.seed

    def record_seed(seed: int) -> None:
        seed_calls.append(seed)
        original_seed(seed)

    monkeypatch.setattr(harness_module.random, "seed", record_seed)

    _submission_harness(tmp_path, SubmissionBackend()).run_grade(23)

    assert seed_calls == [23, 23, 23, 23]
    assert harness_module.random.getstate() == python_state
    restored_numpy_state = harness_module.np.random.get_state()
    np.testing.assert_equal(restored_numpy_state, numpy_state)


def test_correct_case_still_requires_full_credit(tmp_path: Path) -> None:
    harness = _submission_harness(tmp_path, SubmissionBackend(correct_score=0.5))

    with pytest.raises(HarnessError, match="received score 0.5"):
        harness.run_grade(0)


def test_incorrect_case_compares_partial_scores(tmp_path: Path) -> None:
    harness = _submission_harness(
        tmp_path, SubmissionBackend(incorrect_actual_score=0.5)
    )

    with pytest.raises(
        HarnessError, match="incorrect submission partial scores mismatch"
    ):
        harness.run_grade(0)


def test_invalid_case_compares_format_error_keys(tmp_path: Path) -> None:
    harness = _submission_harness(
        tmp_path, SubmissionBackend(invalid_actual_key="different")
    )

    with pytest.raises(
        HarnessError, match="invalid submission format-error keys mismatch"
    ):
        harness.run_grade(0)


def test_grade_can_make_incorrect_submission_ungradable(tmp_path: Path) -> None:
    backend = SubmissionBackend(incorrect_grade_error=True)

    _submission_harness(tmp_path, backend).run_grade(0)

    assert backend.phases.count("grade") == 2
