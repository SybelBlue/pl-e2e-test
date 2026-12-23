from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from prairielearn_e2e.config import DEFAULT_CONFIG
from prairielearn_e2e.contract import Phase
from prairielearn_e2e.discovery import QuestionCase
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.expected_errors import ExpectedErrorAudit
from prairielearn_e2e.question_tests import _run_check
from prairielearn_e2e.question_tests import test_question_grade as run_question_grade
from prairielearn_e2e.question_tests import (
    test_question_references as run_question_references,
)
from prairielearn_e2e.reporting import MANUAL_OUTCOME_SUBTYPE, OUTCOME_SUBTYPE_ATTR


class FakeRequest:
    def __init__(
        self, audit: ExpectedErrorAudit, backend: object | None = None
    ) -> None:
        self.fixtures: dict[str, Any] = {
            "expected_error_audit": audit,
            "prairielearn_backend": backend if backend is not None else object(),
            "harness_config": DEFAULT_CONFIG,
        }
        self.node = SimpleNamespace()

    def getfixturevalue(self, name: str) -> Any:
        return self.fixtures[name]


class LifecycleBackend:
    def __init__(self) -> None:
        self.phases: list[Phase] = []
        self.grade_score: object | None = None
        self.elements = {
            "pl-number-input": object(),
            "pl-question-panel": object(),
            "pl-manual-grading-only": object(),
        }

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        self.phases.append(phase)
        if phase == "grade":
            self.grade_score = data["score"]
        return (html if phase == "render" else None), set()

    def unresolved_elements(self, _html: str) -> set[str]:
        return set()


def _question(tmp_path: Path, rules: list[dict[str, str]]) -> QuestionCase:
    directory = tmp_path / "questions" / "example"
    directory.mkdir(parents=True)
    (directory / "info.json").write_text("{}", encoding="utf-8")
    (directory / ".question-e2e.json").write_text(
        json.dumps({"expected_errors": {"grade": rules}}), encoding="utf-8"
    )
    return QuestionCase(directory, tmp_path)


def _lifecycle_question(tmp_path: Path, grading_method: str) -> QuestionCase:
    schemas = tmp_path / ".prairielearn" / "schemas"
    schemas.mkdir(parents=True)
    (schemas / "infoQuestion.json").write_text("{}", encoding="utf-8")

    directory = tmp_path / "questions" / "hybrid"
    directory.mkdir(parents=True)
    (directory / "info.json").write_text(
        json.dumps(
            {
                "type": "v3",
                "gradingMethod": grading_method,
                "singleVariant": True,
            }
        ),
        encoding="utf-8",
    )
    (directory / "question.html").write_text(
        '<pl-number-input answers-name="answer"></pl-number-input>'
        "<pl-question-panel>"
        "<pl-manual-grading-only>"
        "<p>Rubric for the manually graded explanation.</p>"
        "</pl-manual-grading-only>"
        "</pl-question-panel>",
        encoding="utf-8",
    )
    (directory / "server.py").write_text(
        "def generate(data):\n"
        "    data['correct_answers']['answer'] = 1\n"
        "\n"
        "def test(data):\n"
        "    data['raw_submitted_answers']['answer'] = '1'\n"
        "    data['partial_scores']['answer'] = {'score': 1}\n",
        encoding="utf-8",
    )
    return QuestionCase(directory, tmp_path)


def _rule(
    *,
    exception_type: str | None = None,
    match: str | None = "known",
) -> dict[str, str]:
    rule = {"reason": "upstream issue"}
    if exception_type is not None:
        rule["type"] = exception_type
    if match is not None:
        rule["match"] = match
    return rule


def test_matching_expected_error_is_xfailed_and_recorded(tmp_path: Path) -> None:
    question = _question(
        tmp_path,
        [_rule(match="other"), _rule(match=r"^known failure \d+$")],
    )
    audit = ExpectedErrorAudit()

    def fail(_harness: object, _seed: int) -> None:
        raise HarnessError("known failure 7")

    with pytest.raises(pytest.xfail.Exception, match="expected upstream error"):
        _run_check(
            (question, 3),
            cast(pytest.FixtureRequest, FakeRequest(audit)),
            "grade",
            fail,
        )

    assert audit.missing() == ()


def test_passing_seed_remains_passed_but_requires_audit(tmp_path: Path) -> None:
    question = _question(tmp_path, [_rule()])
    audit = ExpectedErrorAudit()

    _run_check(
        (question, 3),
        cast(pytest.FixtureRequest, FakeRequest(audit)),
        "grade",
        lambda _harness, _seed: None,
    )

    assert [group.group_id for group in audit.missing()] == ["example::grade"]


def test_type_only_rule_matches_any_exception_message(tmp_path: Path) -> None:
    question = _question(
        tmp_path,
        [_rule(exception_type="prairielearn_e2e.errors.HarnessError", match=None)],
    )
    audit = ExpectedErrorAudit()

    def fail(_harness: object, _seed: int) -> None:
        raise HarnessError("a message not named in the rule")

    with pytest.raises(pytest.xfail.Exception, match="expected upstream error"):
        _run_check(
            (question, 3),
            cast(pytest.FixtureRequest, FakeRequest(audit)),
            "grade",
            fail,
        )


@pytest.mark.parametrize(
    ("rule", "exception"),
    [
        (
            _rule(exception_type="builtins.TypeError", match=None),
            HarnessError("known"),
        ),
        (_rule(match="different"), HarnessError("known")),
    ],
)
def test_nonmatching_error_is_not_hidden(
    tmp_path: Path, rule: dict[str, str], exception: Exception
) -> None:
    question = _question(tmp_path, [rule])
    audit = ExpectedErrorAudit()

    def fail(_harness: object, _seed: int) -> None:
        raise exception

    with pytest.raises(type(exception), match=str(exception)):
        _run_check(
            (question, 3),
            cast(pytest.FixtureRequest, FakeRequest(audit)),
            "grade",
            fail,
        )


def test_hybrid_question_runs_automatic_grade_lifecycle(tmp_path: Path) -> None:
    question = _lifecycle_question(tmp_path, "Internal")
    backend = LifecycleBackend()

    run_question_grade(
        (question, 0),
        cast(
            pytest.FixtureRequest,
            FakeRequest(ExpectedErrorAudit(), backend),
        ),
    )

    assert "grade" in backend.phases
    assert backend.phases[-1] == "file"
    assert backend.grade_score == 1


def test_manual_only_question_skips_grade_lifecycle(tmp_path: Path) -> None:
    question = _lifecycle_question(tmp_path, "Manual")
    backend = LifecycleBackend()
    request = FakeRequest(ExpectedErrorAudit(), backend)

    with pytest.raises(
        pytest.skip.Exception, match="question is configured for manual grading"
    ):
        run_question_grade(
            (question, 0),
            cast(pytest.FixtureRequest, request),
        )

    assert backend.phases == []
    assert getattr(request.node, OUTCOME_SUBTYPE_ATTR, None) == MANUAL_OUTCOME_SUBTYPE


def test_manual_question_still_checks_references(tmp_path: Path) -> None:
    question = _lifecycle_question(tmp_path, "Manual")
    backend = LifecycleBackend()

    run_question_references(
        (question, 0),
        cast(pytest.FixtureRequest, FakeRequest(ExpectedErrorAudit(), backend)),
    )

    assert backend.phases == ["prepare", "render", "render", "render"]


@pytest.mark.parametrize("method", ["generate", "prepare", "render"])
def test_references_inherits_prerequisite_skips(tmp_path: Path, method: str) -> None:
    question = _lifecycle_question(tmp_path, "Internal")
    (question.directory / ".question-e2e.json").write_text(
        json.dumps({"skip_methods": {method: "known upstream issue"}}),
        encoding="utf-8",
    )
    backend = LifecycleBackend()

    with pytest.raises(pytest.skip.Exception, match="known upstream issue"):
        run_question_references(
            (question, 0),
            cast(
                pytest.FixtureRequest,
                FakeRequest(ExpectedErrorAudit(), backend),
            ),
        )

    assert backend.phases == []


@pytest.mark.parametrize("method", ["generate", "prepare", "render"])
def test_references_inherits_prerequisite_expected_errors(
    tmp_path: Path, method: str
) -> None:
    question = _lifecycle_question(tmp_path, "Internal")
    (question.directory / ".question-e2e.json").write_text(
        json.dumps(
            {"expected_errors": {method: [_rule(match="known upstream issue")]}}
        ),
        encoding="utf-8",
    )
    (question.directory / "server.py").write_text(
        f"def {method}(data{', html' if method == 'render' else ''}):\n"
        "    raise ValueError('known upstream issue')\n",
        encoding="utf-8",
    )
    audit = ExpectedErrorAudit()

    with pytest.raises(pytest.xfail.Exception, match="expected upstream error"):
        run_question_references(
            (question, 0),
            cast(
                pytest.FixtureRequest,
                FakeRequest(audit, LifecycleBackend()),
            ),
        )

    assert audit.missing() == ()
    assert list(audit.required) == [f"hybrid::{method}"]


def test_references_does_not_inherit_error_rules_for_reference_failures(
    tmp_path: Path,
) -> None:
    question = _lifecycle_question(tmp_path, "Internal")
    (question.directory / ".question-e2e.json").write_text(
        json.dumps(
            {
                "expected_errors": {
                    "prepare": [
                        _rule(
                            exception_type="prairielearn_e2e.errors.HarnessError",
                            match=None,
                        )
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    def fail_references(_harness: object, _seed: int) -> None:
        raise HarnessError("unregistered element")

    with pytest.raises(HarnessError, match="unregistered element"):
        _run_check(
            (question, 0),
            cast(pytest.FixtureRequest, FakeRequest(ExpectedErrorAudit())),
            "references",
            fail_references,
        )
