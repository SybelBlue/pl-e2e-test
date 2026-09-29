from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from prairielearn_e2e.config import DEFAULT_CONFIG
from prairielearn_e2e.discovery import QuestionCase
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.expected_errors import ExpectedErrorAudit
from prairielearn_e2e.question_tests import _run_check


class FakeRequest:
    def __init__(self, audit: ExpectedErrorAudit) -> None:
        self.fixtures: dict[str, Any] = {
            "expected_error_audit": audit,
            "prairielearn_backend": object(),
            "harness_config": DEFAULT_CONFIG,
        }

    def getfixturevalue(self, name: str) -> Any:
        return self.fixtures[name]


def _question(tmp_path: Path, rules: list[dict[str, str]]) -> QuestionCase:
    directory = tmp_path / "questions" / "example"
    directory.mkdir(parents=True)
    (directory / "info.json").write_text("{}", encoding="utf-8")
    (directory / ".question-e2e.json").write_text(
        json.dumps({"expected_errors": {"grade": rules}}), encoding="utf-8"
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
