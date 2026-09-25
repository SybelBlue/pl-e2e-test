"""Pytest integration for installed PrairieLearn question lifecycle tests."""

from __future__ import annotations

import secrets
import shlex
from pathlib import Path
from typing import Any, cast

import pytest

from .backend import PrairieLearnBackend
from .discovery import QuestionCase, discover_questions, variant_seeds
from .errors import HarnessError


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("prairielearn-e2e")
    group.addoption(
        "--course-root",
        metavar="PATH",
        help="PrairieLearn course root (default: current working directory)",
    )
    group.addoption(
        "--question-path",
        action="append",
        default=[],
        metavar="PATH",
        help="info.json, question directory, or parent directory (repeatable)",
    )
    group.addoption(
        "--prairielearn-path",
        metavar="PATH",
        help=(
            "PrairieLearn Git repository containing the installed pinned revision "
            "(default: managed user cache)"
        ),
    )
    group.addoption(
        "--seed-count",
        type=int,
        default=3,
        metavar="N",
        help="number of variant seeds to test (default: 3)",
    )
    group.addoption(
        "--fuzz-seed",
        type=int,
        metavar="N",
        help="master seed used to generate reproducible pseudo-random variant seeds",
    )
    group.addoption(
        "--fuzz-seeds",
        action="store_true",
        help="generate a master seed when --fuzz-seed is not provided",
    )
    group.addoption(
        "--seed-replay-command",
        default="pl-e2e-test",
        metavar="COMMAND",
        help="command shown in fuzz-seed replay instructions",
    )


def _course_root(config: pytest.Config) -> Path:
    configured = cast(str | None, config.getoption("course_root"))
    return Path(configured or Path.cwd()).resolve()


def pytest_configure(config: pytest.Config) -> None:
    for marker, description in (
        ("generate", "question generate-phase lifecycle checks"),
        ("prepare", "question prepare-phase lifecycle checks"),
        ("render", "question render-phase lifecycle checks"),
        ("grade", "question grading lifecycle checks"),
    ):
        config.addinivalue_line("markers", f"{marker}: {description}")

    fuzz_seeds = cast(bool, config.getoption("fuzz_seeds"))
    fuzz_seed = cast(int | None, config.getoption("fuzz_seed"))
    if fuzz_seeds and fuzz_seed is None:
        config.option.fuzz_seed = secrets.randbits(64)


def pytest_report_header(config: pytest.Config) -> str | None:
    paths = cast(list[str], config.getoption("question_path"))
    fuzz_seeds = cast(bool, config.getoption("fuzz_seeds"))
    fuzz_seed = cast(int | None, config.getoption("fuzz_seed"))
    replay_command = cast(str, config.getoption("seed_replay_command"))
    prairielearn_path = cast(str | None, config.getoption("prairielearn_path"))
    if not paths:
        return None

    seed_count = cast(int, config.getoption("seed_count"))
    try:
        seeds = variant_seeds({}, seed_count, fuzz_seed)
    except ValueError:
        return None
    seed_list = f"E2E variant seeds: {', '.join(str(seed) for seed in seeds)}"
    if fuzz_seed is None:
        return seed_list
    if not fuzz_seeds:
        return None
    replay = f"{replay_command} --fuzz-seed {fuzz_seed}"
    if prairielearn_path is not None:
        replay += f" --prairielearn-path {shlex.quote(prairielearn_path)}"
    return "\n".join(
        (
            f"E2E fuzz seed: {fuzz_seed}",
            seed_list,
            f"Replay with: {replay}",
        )
    )


def _cases(config: pytest.Config) -> list[tuple[QuestionCase | None, int]]:
    paths = cast(list[str], config.getoption("question_path"))
    if not paths:
        return [(None, 0)]
    seed_count = cast(int, config.getoption("seed_count"))
    fuzz_seed = cast(int | None, config.getoption("fuzz_seed"))
    if seed_count < 1:
        raise pytest.UsageError("--seed-count must be at least 1")
    try:
        questions = discover_questions(paths, _course_root(config))
    except (HarnessError, ValueError) as exc:
        raise pytest.UsageError(str(exc)) from exc

    result: list[tuple[QuestionCase | None, int]] = []
    for question in questions:
        try:
            metadata: dict[str, Any] = question.unvalidated_metadata()
        except HarnessError:
            metadata = {}
        try:
            e2e_config = question.e2e_config()
            seeds = variant_seeds(
                metadata,
                seed_count,
                fuzz_seed,
                regression_seeds=e2e_config.regression_seeds,
            )
        except HarnessError as exc:
            raise pytest.UsageError(str(exc)) from exc
        except ValueError as exc:
            raise pytest.UsageError(f"{question.qid}: {exc}") from exc
        result.extend((question, seed) for seed in seeds)
    return result


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "question_variant" not in metafunc.fixturenames:
        return
    cases = _cases(metafunc.config)
    ids = [
        "no-question-paths" if question is None else f"{question.qid}[seed={seed}]"
        for question, seed in cases
    ]
    metafunc.parametrize("question_variant", cases, ids=ids)


@pytest.fixture(scope="session")
def prairielearn_backend(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> PrairieLearnBackend:
    clone = cast(str | None, request.config.getoption("prairielearn_path"))
    return PrairieLearnBackend.from_environment(
        _course_root(request.config),
        tmp_path_factory.mktemp("prairielearn-core"),
        clone,
    )
