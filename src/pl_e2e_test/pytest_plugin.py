"""Pytest integration for installed PrairieLearn question lifecycle tests."""

from __future__ import annotations

import ast
import secrets
import shlex
import shutil
import sys
import time
import warnings
from collections.abc import Generator, Hashable
from functools import cache
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import Any, cast

import pytest

from .backend import PrairieLearnBackend
from .config import HarnessConfig, load_config
from .discovery import (
    LIFECYCLE_METHODS,
    QuestionCase,
    discover_questions,
    variant_seeds,
)
from .errors import FileReferenceError, HarnessError
from .expected_errors import ExpectedErrorAudit, ExpectedErrorGroup
from .metadata import ensure_question_schema
from .reporting import (
    OUTCOME_SUBTYPE_ATTR,
    SOURCE_LOCATION_ATTR,
    ShardReportRecorder,
    SourceLocation,
    serialize_pytest_report,
)
from .runtime import (
    RuntimeContext,
    RuntimeOptions,
    active_runtime,
    current_identity,
    runtime_matches_selector,
    validate_active_runtime,
)
from .server import HOOKS
from .sharding import Shard, parse_shard, selected_group_keys

_CONFIG_KEY: pytest.StashKey[HarnessConfig] = pytest.StashKey()
_REPORTER_KEY: pytest.StashKey[ShardReportRecorder] = pytest.StashKey()
_EMPTY_SHARD_KEY: pytest.StashKey[bool] = pytest.StashKey()
_EXPECTED_ERROR_AUDIT_KEY: pytest.StashKey[ExpectedErrorAudit] = pytest.StashKey()
_INSTALLED_TEST_PATH = Path(__file__).with_name("question_tests.py").resolve()
_active_recorder: ShardReportRecorder | None = None


def _active_runtime() -> RuntimeContext | None:
    try:
        return active_runtime()
    except HarnessError as exc:
        raise pytest.UsageError(
            f"unable to use active PrairieLearn runtime: {exc}"
        ) from exc


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("prairielearn-e2e")
    group.addoption(
        "--config",
        dest="e2e_config",
        metavar="PATH",
        help="TOML config (default: COURSE_ROOT/pyproject.toml)",
    )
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
        "--prairielearn-version",
        metavar="SELECTOR",
        help=(
            "PrairieLearn selector: latest, full commit, or unambiguous branch/tag "
            "(default: tool.pl-e2e-test.prairielearnVersion or latest)"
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
        default="pl-e2e-test run",
        metavar="COMMAND",
        help="command shown in fuzz-seed replay instructions",
    )
    group.addoption(
        "--shard",
        type=parse_shard,
        metavar="INDEX/COUNT",
        help="run one one-based shard of the selected question variants",
    )
    group.addoption(
        "--shard-report",
        metavar="PATH",
        help="write a mergeable JSON result blob for this shard",
    )


def _course_root(config: pytest.Config) -> Path:
    configured = cast(str | None, config.getoption("course_root"))
    return Path(configured or Path.cwd()).resolve()


def pytest_configure(config: pytest.Config) -> None:
    global _active_recorder

    selected_version = cast(str | None, config.getoption("prairielearn_version"))
    runtime = _active_runtime()
    if selected_version is not None:
        if runtime is None:
            raise pytest.UsageError(
                "--prairielearn-version requires the pl-e2e-test launcher so the "
                "selected PrairieLearn Python package and elements can be activated"
            )
        if not runtime_matches_selector(runtime, selected_version):
            raise pytest.UsageError(
                f"active PrairieLearn runtime {runtime.identity.commit} does not "
                f"match requested selector {selected_version!r}"
            )
    selected_path = cast(str | None, config.getoption("prairielearn_path"))
    if runtime is not None and selected_path is not None:
        try:
            validate_active_runtime(
                runtime,
                RuntimeOptions(
                    course_root=_course_root(config),
                    config_path=None,
                    selector=selected_version or runtime.identity.selector,
                    prairielearn_path=Path(selected_path).resolve(),
                ),
            )
        except HarnessError as exc:
            raise pytest.UsageError(str(exc)) from exc

    expected_error_audit = ExpectedErrorAudit()
    config.stash[_EXPECTED_ERROR_AUDIT_KEY] = expected_error_audit

    for marker, description in (
        ("generate", "question generate-phase lifecycle checks"),
        ("prepare", "question prepare-phase lifecycle checks"),
        ("references", "question element-reference scope checks"),
        ("render", "question render-phase lifecycle checks"),
        ("grade", "question grading lifecycle checks"),
    ):
        config.addinivalue_line("markers", f"{marker}: {description}")

    config_path = cast(str | None, config.getoption("e2e_config"))
    try:
        config.stash[_CONFIG_KEY] = load_config(
            config_path, course_root=_course_root(config)
        )
    except (OSError, ValueError, TypeError) as exc:
        raise pytest.UsageError(
            f"unable to load harness config {config_path!r}: {exc}"
        ) from exc

    fuzz_seeds = cast(bool, config.getoption("fuzz_seeds"))
    fuzz_seed = cast(int | None, config.getoption("fuzz_seed"))
    shard = cast(Shard | None, config.getoption("shard"))
    shard_report = cast(str | None, config.getoption("shard_report"))
    if shard_report is not None and shard is None:
        raise pytest.UsageError("--shard-report requires --shard")
    if shard is not None and fuzz_seeds and fuzz_seed is None:
        raise pytest.UsageError(
            "sharded fuzz runs require an explicit shared --fuzz-seed"
        )
    if fuzz_seeds and fuzz_seed is None:
        config.option.fuzz_seed = secrets.randbits(64)
        fuzz_seed = cast(int, config.option.fuzz_seed)
    if shard_report is not None:
        report_path = Path(shard_report)
        try:
            report_path.unlink(missing_ok=True)
        except OSError as exc:
            raise pytest.UsageError(
                f"unable to replace shard report {report_path}: {exc}"
            ) from exc
        try:
            identity = current_identity(_course_root(config))
        except (HarnessError, PackageNotFoundError) as exc:
            raise pytest.UsageError(
                f"unable to identify PrairieLearn for shard report: {exc}"
            ) from exc
        recorder = ShardReportRecorder(
            path=report_path,
            shard=cast(Shard, shard),
            fuzz_seed=fuzz_seed,
            prairielearn=identity,
        )
        recorder.expected_error_audit = expected_error_audit
        config.stash[_REPORTER_KEY] = recorder
        _active_recorder = recorder


def pytest_report_header(config: pytest.Config) -> str | None:
    paths = cast(list[str], config.getoption("question_path"))
    fuzz_seeds = cast(bool, config.getoption("fuzz_seeds"))
    fuzz_seed = cast(int | None, config.getoption("fuzz_seed"))
    replay_command = cast(str, config.getoption("seed_replay_command"))
    prairielearn_path = cast(str | None, config.getoption("prairielearn_path"))
    shard = cast(Shard | None, config.getoption("shard"))
    if not paths and shard is None:
        return None

    lines: list[str] = []
    runtime = _active_runtime()
    if runtime is not None:
        lines.append(
            "PrairieLearn: "
            f"{runtime.identity.url}@{runtime.identity.commit} "
            f"(selector {runtime.identity.selector!r})"
        )
    if shard is not None:
        lines.append(f"E2E shard: {shard}")
    if paths:
        seed_count = cast(int, config.getoption("seed_count"))
        try:
            seeds = variant_seeds({}, seed_count, fuzz_seed)
        except ValueError:
            return "\n".join(lines) or None
        seed_list = f"E2E variant seeds: {', '.join(str(seed) for seed in seeds)}"
        if fuzz_seed is None:
            lines.append(seed_list)
        elif fuzz_seeds:
            replay = f"{replay_command} --fuzz-seed {fuzz_seed}"
            if runtime is not None:
                replay += f" --prairielearn-version {runtime.identity.commit}"
            if prairielearn_path is not None:
                replay += f" --prairielearn-path {shlex.quote(prairielearn_path)}"
            config_path = cast(str | None, config.getoption("e2e_config"))
            if config_path is not None:
                replay += f" --config {shlex.quote(config_path)}"
            if shard is not None:
                replay += f" --shard {shard}"
            lines.extend(
                (
                    f"E2E fuzz seed: {fuzz_seed}",
                    seed_list,
                    f"Replay with: {replay}",
                )
            )
    return "\n".join(lines) or None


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


@cache
def _declared_hook_lines(server_path: Path) -> dict[str, int]:
    try:
        module = ast.parse(
            server_path.read_text(encoding="utf-8"), filename=str(server_path)
        )
    except (OSError, SyntaxError, UnicodeError):
        return {}
    return {
        statement.name: statement.lineno
        for statement in module.body
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef)
        and statement.name in HOOKS
    }


def _relative_source_path(path: Path, course_root: Path) -> str:
    try:
        return path.relative_to(course_root).as_posix()
    except ValueError:
        return path.as_posix()


def _lifecycle_method(item: pytest.Item) -> str | None:
    return next(
        (
            method
            for method in LIFECYCLE_METHODS
            if item.get_closest_marker(method) is not None
        ),
        None,
    )


def _exception_chain(exception: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exception
    while current is not None and id(current) not in seen:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    chain.reverse()
    return chain


def _traceback_source(
    exception: BaseException, server_path: Path
) -> tuple[int, str | None] | None:
    resolved_server_path = server_path.resolve()
    for chained in _exception_chain(exception):
        frames: list[tuple[int, str]] = []
        traceback = chained.__traceback__
        while traceback is not None:
            code = traceback.tb_frame.f_code
            try:
                frame_path = Path(code.co_filename).resolve()
            except OSError:
                frame_path = Path(code.co_filename)
            if frame_path == resolved_server_path:
                frames.append((traceback.tb_lineno, code.co_name))
            traceback = traceback.tb_next
        if frames:
            method = next((name for _, name in reversed(frames) if name in HOOKS), None)
            return frames[-1][0], method
        if isinstance(chained, SyntaxError) and chained.filename is not None:
            try:
                syntax_path = Path(chained.filename).resolve()
            except OSError:
                syntax_path = Path(chained.filename)
            if syntax_path == resolved_server_path and chained.lineno is not None:
                return chained.lineno, None
    return None


def _item_source_location(
    item: pytest.Item, exception: BaseException | None
) -> SourceLocation | None:
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return None
    question_variant = callspec.params.get("question_variant")
    if not (
        isinstance(question_variant, tuple)
        and len(question_variant) == 2
        and isinstance(question_variant[0], QuestionCase)
        and isinstance(question_variant[1], int)
    ):
        return None
    question, seed = question_variant
    method = _lifecycle_method(item)
    server_path = question.directory / "server.py"
    if not server_path.is_file():
        return SourceLocation(
            path=_relative_source_path(
                question.directory / "question.html"
                if method == "references"
                else question.info_path,
                question.course_root,
            ),
            method="references" if method == "references" else None,
            seed=seed,
        )
    path = _relative_source_path(server_path, question.course_root)
    if isinstance(exception, FileReferenceError) and exception.file_hook_defined:
        line = _declared_hook_lines(server_path).get("file")
        return SourceLocation(path=path, line=line, method="file", seed=seed)
    if exception is not None:
        traceback_source = _traceback_source(exception, server_path)
        if traceback_source is not None:
            line, method = traceback_source
            return SourceLocation(path=path, line=line, method=method, seed=seed)
    if method == "references":
        return SourceLocation(
            path=_relative_source_path(
                question.directory / "question.html", question.course_root
            ),
            method=method,
            seed=seed,
        )
    line = _declared_hook_lines(server_path).get(method) if method is not None else None
    return SourceLocation(
        path=path,
        line=line,
        method=method if line is not None else None,
        seed=seed,
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    exception = call.excinfo.value if call.excinfo is not None else None
    source_location = _item_source_location(item, exception)
    if source_location is not None:
        setattr(report, SOURCE_LOCATION_ATTR, source_location)
    outcome_subtype = getattr(item, OUTCOME_SUBTYPE_ATTR, None)
    if report.outcome == "skipped" and outcome_subtype is not None:
        setattr(report, OUTCOME_SUBTYPE_ATTR, outcome_subtype)
    return report


def _shard_group(item: pytest.Item) -> Hashable:
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return ("item", item.nodeid)
    question_variant = callspec.params.get("question_variant")
    if not (
        isinstance(question_variant, tuple)
        and len(question_variant) == 2
        and isinstance(question_variant[1], int)
    ):
        return ("item", item.nodeid)
    question, seed = question_variant
    qid = None if question is None else question.qid
    return ("question-variant", qid, seed)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    shard = cast(Shard | None, config.getoption("shard"))
    if shard is None:
        return

    full_items = list(items)
    keys = [_shard_group(item) for item in full_items]
    selected_keys = selected_group_keys(keys, shard)
    selected = [
        item for item, key in zip(full_items, keys, strict=True) if key in selected_keys
    ]
    deselected = [item for item in full_items if item not in selected]
    items[:] = selected
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    config.stash[_EMPTY_SHARD_KEY] = bool(full_items) and not selected

    recorder = config.stash.get(_REPORTER_KEY, None)
    if recorder is not None:
        recorder.set_collection(
            [item.nodeid for item in full_items], [item.nodeid for item in selected]
        )


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if _active_recorder is not None:
        _active_recorder.reports.append(serialize_pytest_report(report))


def _missing_expected_error_report(group: ExpectedErrorGroup) -> pytest.TestReport:
    now = time.time()
    return pytest.TestReport(
        nodeid=(f"pl_e2e_test::expected_error_audit[{group.question}:{group.method}]"),
        location=(group.config_path, None, f"expected error audit: {group.method}"),
        keywords={},
        outcome="failed",
        longrepr=(
            f"Expected upstream error was not observed for {group.question} during "
            f"{group.method}; all selected cases passed. Remove or update "
            f"expected_errors in {group.config_path}."
        ),
        when="call",
        duration=0.0,
        start=now,
        stop=now,
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtestloop(session: pytest.Session) -> Generator[None, object, object]:
    if (
        not session.config.getoption("collectonly")
        and session.config.getoption("question_path")
        and any(
            getattr(item, "path", None) == _INSTALLED_TEST_PATH
            for item in session.items
        )
    ):
        try:
            ensure_question_schema(_course_root(session.config), _active_runtime())
        except HarnessError as exc:
            raise pytest.UsageError(str(exc)) from exc
    result = yield
    shard = cast(Shard | None, session.config.getoption("shard"))
    if shard is not None or session.testsfailed:
        return result
    audit = session.config.stash[_EXPECTED_ERROR_AUDIT_KEY]
    missing = audit.missing()
    session.testscollected += len(missing)
    for group in missing:
        session.config.hook.pytest_runtest_logreport(
            report=_missing_expected_error_report(group)
        )
        session.testsfailed += 1
    return result


def pytest_collectreport(report: pytest.CollectReport) -> None:
    if _active_recorder is not None and report.failed:
        _active_recorder.collection_errors.append(serialize_pytest_report(report))


def pytest_warning_recorded(
    warning_message: warnings.WarningMessage,
    when: str,
    nodeid: str,
    location: tuple[str, int, str] | None,
) -> None:
    if _active_recorder is not None:
        message = warning_message.message
        _active_recorder.warnings.append(
            {
                "message": str(message),
                "category": type(message).__name__,
                "when": when,
                "nodeid": nodeid,
                "location": list(location) if location is not None else None,
            }
        )


def pytest_internalerror(excrepr: object, excinfo: object) -> None:
    del excinfo
    if _active_recorder is not None:
        _active_recorder.internal_errors.append(str(excrepr))


def pytest_keyboard_interrupt(excinfo: object) -> None:
    if _active_recorder is not None:
        _active_recorder.interrupted.append(str(excinfo))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if (
        session.config.stash.get(_EMPTY_SHARD_KEY, False)
        and exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED
    ):
        session.exitstatus = pytest.ExitCode.OK
    recorder = session.config.stash.get(_REPORTER_KEY, None)
    if recorder is None:
        return
    if not recorder.fingerprint:
        recorder.set_collection((), ())
    try:
        recorder.write(int(session.exitstatus))
    except OSError as exc:
        session.exitstatus = pytest.ExitCode.INTERNAL_ERROR
        print(
            f"ERROR: unable to write shard report {recorder.path}: {exc}",
            file=sys.stderr,
        )


def pytest_unconfigure(config: pytest.Config) -> None:
    global _active_recorder

    recorder = config.stash.get(_REPORTER_KEY, None)
    if recorder is _active_recorder:
        _active_recorder = None


def _isolated_runtime_elements(runtime_root: Path, destination: Path) -> Path:
    elements = destination / "elements"
    shutil.copytree(runtime_root / "elements", elements)
    return elements


@pytest.fixture(scope="session")
def prairielearn_backend(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> PrairieLearnBackend:
    runtime = _active_runtime()
    if runtime is not None:
        elements = _isolated_runtime_elements(
            runtime.root, tmp_path_factory.mktemp("prairielearn-runtime")
        )
        return PrairieLearnBackend(
            course_root=_course_root(request.config),
            core_elements_path=elements,
            commit=runtime.identity.commit,
        )
    clone = cast(str | None, request.config.getoption("prairielearn_path"))
    return PrairieLearnBackend.from_environment(
        _course_root(request.config),
        tmp_path_factory.mktemp("prairielearn-core"),
        clone,
    )


@pytest.fixture(scope="session")
def harness_config(request: pytest.FixtureRequest) -> HarnessConfig:
    return request.config.stash[_CONFIG_KEY]


@pytest.fixture(scope="session")
def expected_error_audit(request: pytest.FixtureRequest) -> ExpectedErrorAudit:
    return request.config.stash[_EXPECTED_ERROR_AUDIT_KEY]
