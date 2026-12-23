"""Installed pytest cases for the PrairieLearn question lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

from .backend import PrairieLearnBackend
from .discovery import LifecycleMethod, QuestionCase
from .errors import UnsupportedQuestion
from .expected_errors import ExpectedErrorAudit
from .harness import QuestionHarness, ReferencePrerequisiteError
from .reporting import MANUAL_OUTCOME_SUBTYPE, OUTCOME_SUBTYPE_ATTR

type LifecycleCheck = Callable[[QuestionHarness, int], object]


def _run_check(
    question_variant: tuple[QuestionCase | None, int],
    request: pytest.FixtureRequest,
    method: LifecycleMethod,
    check: LifecycleCheck,
) -> None:
    question, seed = question_variant
    if question is None:
        pytest.skip("pass one or more --question-path values to select content")
    assert question is not None
    config = question.e2e_config()
    skip_methods = (
        ("references", "generate", "prepare", "render")
        if method == "references"
        else (method,)
    )
    for skip_method in skip_methods:
        if reason := config.skip_methods.get(skip_method):
            pytest.skip(reason)
    expected_errors = question.e2e_expected_errors(method)
    audit: ExpectedErrorAudit | None = None
    group = None
    if expected_errors:
        audit = cast(
            ExpectedErrorAudit, request.getfixturevalue("expected_error_audit")
        )
        group = audit.require(
            question=question.qid,
            method=method,
            config_path=str(question.e2e_config_path),
        )
    backend: PrairieLearnBackend = request.getfixturevalue("prairielearn_backend")
    try:
        check(
            QuestionHarness(
                question, backend, config=request.getfixturevalue("harness_config")
            ),
            seed,
        )
    except Exception as error:
        exc = error.cause if isinstance(error, ReferencePrerequisiteError) else error
        if isinstance(exc, UnsupportedQuestion):
            pytest.skip(str(exc))
        rules = [(method, rule) for rule in expected_errors]
        if method == "references" and isinstance(error, ReferencePrerequisiteError):
            rules = [
                (error.method, rule)
                for rule in config.expected_errors.get(error.method, ())
            ] + rules
        match = next(
            ((rule_method, rule) for rule_method, rule in rules if rule.matches(exc)),
            None,
        )
        if match is None:
            if exc is not error:
                raise exc from error
            raise
        rule_method, matching_rule = match
        if audit is None:
            audit = cast(
                ExpectedErrorAudit, request.getfixturevalue("expected_error_audit")
            )
        matching_group = (
            group
            if rule_method == method
            else audit.require(
                question=question.qid,
                method=rule_method,
                config_path=str(question.e2e_config_path),
            )
        )
        assert matching_group is not None
        audit.record_match(matching_group)
        exception_type = type(exc)
        qualified_type = f"{exception_type.__module__}.{exception_type.__qualname__}"
        pytest.xfail(
            f"expected upstream error: {matching_rule.reason} [{qualified_type}: {exc}]"
        )


@pytest.mark.generate
def test_question_generate(
    question_variant: tuple[QuestionCase | None, int],
    request: pytest.FixtureRequest,
) -> None:
    _run_check(question_variant, request, "generate", QuestionHarness.run_generate)


@pytest.mark.prepare
def test_question_prepare(
    question_variant: tuple[QuestionCase | None, int],
    request: pytest.FixtureRequest,
) -> None:
    _run_check(question_variant, request, "prepare", QuestionHarness.run_prepare)


@pytest.mark.references
def test_question_references(
    question_variant: tuple[QuestionCase | None, int],
    request: pytest.FixtureRequest,
) -> None:
    _run_check(question_variant, request, "references", QuestionHarness.run_references)


@pytest.mark.render
def test_question_render(
    question_variant: tuple[QuestionCase | None, int],
    request: pytest.FixtureRequest,
) -> None:
    _run_check(question_variant, request, "render", QuestionHarness.run_render)


@pytest.mark.grade
def test_question_grade(
    question_variant: tuple[QuestionCase | None, int],
    request: pytest.FixtureRequest,
) -> None:
    question, _ = question_variant
    if question is not None and question.is_manual_grading():
        setattr(request.node, OUTCOME_SUBTYPE_ATTR, MANUAL_OUTCOME_SUBTYPE)
        pytest.skip("question is configured for manual grading")
    _run_check(question_variant, request, "grade", QuestionHarness.run_grade)
