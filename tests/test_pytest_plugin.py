from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.console import Console

from prairielearn_e2e import pytest_plugin, reporting
from prairielearn_e2e.discovery import QuestionCase
from prairielearn_e2e.errors import FileReferenceError
from prairielearn_e2e.reporting import NativeReporter
from prairielearn_e2e.sharding import Shard
from prairielearn_e2e.ui import CliContext

pytest_plugins = ("pytester",)


class FakeConfig:
    def __init__(self, prairielearn_path: str | None) -> None:
        self.options: dict[str, Any] = {
            "e2e_config": None,
            "course_root": None,
            "question_path": ["questions/example"],
            "fuzz_seeds": True,
            "fuzz_seed": 12345,
            "seed_replay_command": "pl-e2e-test",
            "prairielearn_path": prairielearn_path,
            "prairielearn_version": None,
            "seed_count": 1,
            "shard": None,
            "shard_report": None,
        }
        self.stash: dict[object, object] = {}

    def getoption(self, name: str) -> Any:
        return self.options[name]

    def addinivalue_line(self, name: str, line: str) -> None:
        del name, line


@pytest.mark.parametrize(
    ("prairielearn_path", "expected_replay"),
    [
        (None, "Replay with: pl-e2e-test --fuzz-seed 12345"),
        (
            "/tmp/PrairieLearn clone",
            (
                "Replay with: pl-e2e-test --fuzz-seed 12345 "
                "--prairielearn-path '/tmp/PrairieLearn clone'"
            ),
        ),
    ],
)
def test_replay_command_uses_selected_repository_source(
    prairielearn_path: str | None, expected_replay: str
) -> None:
    header = pytest_plugin.pytest_report_header(
        cast(pytest.Config, FakeConfig(prairielearn_path))
    )

    assert header is not None
    assert expected_replay in header.splitlines()


def test_report_header_includes_shard_and_exact_replay() -> None:
    config = FakeConfig(None)
    config.options["shard"] = Shard(2, 4)

    header = pytest_plugin.pytest_report_header(cast(pytest.Config, config))

    assert header is not None
    assert "E2E shard: 2/4" in header.splitlines()
    assert "Replay with: pl-e2e-test --fuzz-seed 12345 --shard 2/4" in header


def test_report_header_identifies_runtime_and_replays_exact_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime_root = tmp_path / "runtime"
    (runtime_root / "python").mkdir(parents=True)
    (runtime_root / "python" / "pyproject.toml").write_text("[project]\n")
    (runtime_root / "elements").mkdir()
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(runtime_root))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/PrairieLearn.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)

    header = pytest_plugin.pytest_report_header(cast(pytest.Config, FakeConfig(None)))

    assert header is not None
    assert f"PrairieLearn: https://example.test/PrairieLearn.git@{'a' * 40}" in header
    assert f"--prairielearn-version {'a' * 40}" in header


def test_active_runtime_elements_are_isolated_per_test_session(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    source = runtime_root / "elements/pl-example"
    source.mkdir(parents=True)
    (source / "info.json").write_text("{}")
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()

    first = pytest_plugin._isolated_runtime_elements(runtime_root, first_root)
    (first / "pl-example/scratch.txt").write_text("state")
    second = pytest_plugin._isolated_runtime_elements(runtime_root, second_root)

    assert not (runtime_root / "elements/pl-example/scratch.txt").exists()
    assert not (second / "pl-example/scratch.txt").exists()


def test_reference_failure_points_to_question_html(tmp_path: Path) -> None:
    question_dir = tmp_path / "questions" / "example"
    question_dir.mkdir(parents=True)
    (question_dir / "server.py").write_text("", encoding="utf-8")
    question = QuestionCase(question_dir, tmp_path)
    item = SimpleNamespace(
        callspec=SimpleNamespace(params={"question_variant": (question, 17)}),
        get_closest_marker=lambda name: object() if name == "references" else None,
    )

    location = pytest_plugin._item_source_location(cast(pytest.Item, item), None)

    assert location is not None
    assert location.path == "questions/example/question.html"
    assert location.method == "references"
    assert location.seed == 17

    (question_dir / "server.py").unlink()
    without_server = pytest_plugin._item_source_location(cast(pytest.Item, item), None)
    assert without_server is not None
    assert without_server.path == location.path
    assert without_server.method == "references"


def test_empty_dynamic_file_points_to_file_hook(tmp_path: Path) -> None:
    question_dir = tmp_path / "questions/example"
    question_dir.mkdir(parents=True)
    (question_dir / "server.py").write_text(
        "def file(data):\n    return None\n", encoding="utf-8"
    )
    question = QuestionCase(question_dir, tmp_path)
    item = SimpleNamespace(
        callspec=SimpleNamespace(params={"question_variant": (question, 17)}),
        get_closest_marker=lambda name: object() if name == "references" else None,
    )
    error = FileReferenceError("empty", file_hook_defined=True)

    location = pytest_plugin._item_source_location(cast(pytest.Item, item), error)

    assert location is not None
    assert location.path == "questions/example/server.py"
    assert location.line == 1
    assert location.method == "file"
    assert location.seed == 17


def test_shard_report_requires_sharding() -> None:
    config = FakeConfig(None)
    config.options["fuzz_seeds"] = False
    config.options["fuzz_seed"] = None
    config.options["shard_report"] = "report.json"

    with pytest.raises(pytest.UsageError, match="--shard-report requires --shard"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_sharded_random_fuzzing_requires_shared_seed() -> None:
    config = FakeConfig(None)
    config.options["fuzz_seeds"] = True
    config.options["fuzz_seed"] = None
    config.options["shard"] = Shard(1, 2)

    with pytest.raises(pytest.UsageError, match="explicit shared --fuzz-seed"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_direct_pytest_rejects_unactivated_prairielearn_version() -> None:
    config = FakeConfig(None)
    config.options["prairielearn_version"] = "main"

    with pytest.raises(pytest.UsageError, match="requires the pl-e2e-test launcher"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_invalid_active_runtime_is_a_usage_error_at_every_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def invalid_runtime() -> None:
        raise pytest_plugin.HarnessError("runtime environment is incomplete")

    monkeypatch.setattr(pytest_plugin, "active_runtime", invalid_runtime)
    config = cast(pytest.Config, FakeConfig(None))

    with pytest.raises(pytest.UsageError, match="runtime environment is incomplete"):
        pytest_plugin.pytest_configure(config)
    with pytest.raises(pytest.UsageError, match="runtime environment is incomplete"):
        pytest_plugin.pytest_report_header(config)
    fixture = cast(Any, pytest_plugin.prairielearn_backend).__wrapped__
    with pytest.raises(pytest.UsageError, match="runtime environment is incomplete"):
        fixture(None, None)


def test_direct_pytest_rejects_selector_mismatched_with_active_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime_root = tmp_path / "runtime"
    (runtime_root / "python").mkdir(parents=True)
    (runtime_root / "python" / "pyproject.toml").write_text("[project]\n")
    (runtime_root / "elements").mkdir()
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(runtime_root))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/PrairieLearn.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)
    config = FakeConfig(None)
    config.options["prairielearn_version"] = "b" * 40

    with pytest.raises(pytest.UsageError, match="does not match requested selector"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_direct_pytest_rejects_repository_mismatched_with_active_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime_root = tmp_path / "runtime"
    (runtime_root / "python").mkdir(parents=True)
    (runtime_root / "python" / "pyproject.toml").write_text("[project]\n")
    (runtime_root / "elements").mkdir()
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(runtime_root))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/PrairieLearn.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)
    config = FakeConfig(str(tmp_path / "other-repository"))

    def reject(runtime: object, options: pytest_plugin.RuntimeOptions) -> None:
        assert options.prairielearn_path == tmp_path / "other-repository"
        raise pytest_plugin.HarnessError(
            "active runtime does not match requested repository"
        )

    monkeypatch.setattr(pytest_plugin, "validate_active_runtime", reject)

    with pytest.raises(pytest.UsageError, match="does not match requested repository"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_shard_report_identity_failure_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = FakeConfig(None)
    config.options["fuzz_seeds"] = False
    config.options["shard"] = Shard(1, 2)
    config.options["shard_report"] = str(tmp_path / "report.json")

    def fail_identity(course_root: Path) -> None:
        raise pytest_plugin.HarnessError("not installed from Git")

    monkeypatch.setattr(pytest_plugin, "current_identity", fail_identity)

    with pytest.raises(pytest.UsageError, match="unable to identify PrairieLearn"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_serial_run_emits_synthetic_failure_for_unobserved_expected_error(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        def test_passing_seed(expected_error_audit):
            expected_error_audit.require(
                question="chapter/example",
                method="grade",
                config_path="questions/chapter/example/.question-e2e.json",
            )
        """
    )

    result = pytester.runpytest(
        "-p", "prairielearn_e2e.pytest_plugin", "--junitxml=results.xml"
    )

    result.assert_outcomes(passed=1, failed=1)
    assert "expected_error_audit[chapter/example:grade]" in result.stdout.str()
    assert "[200%]" not in result.stdout.str()
    junit = pytester.path / "results.xml"
    assert "Expected upstream error was not observed" in junit.read_text()


def test_serial_expected_error_audit_accepts_a_match(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        def test_matching_seed(expected_error_audit):
            group = expected_error_audit.require(
                question="chapter/example",
                method="grade",
                config_path="questions/chapter/example/.question-e2e.json",
            )
            expected_error_audit.record_match(group)
        """
    )

    result = pytester.runpytest("-p", "prairielearn_e2e.pytest_plugin")

    result.assert_outcomes(passed=1)


def test_runtime_match_uses_native_xfail_output(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        """
        import json

        import pytest

        from prairielearn_e2e.config import DEFAULT_CONFIG
        from prairielearn_e2e.discovery import QuestionCase
        from prairielearn_e2e.errors import HarnessError
        from prairielearn_e2e.question_tests import _run_check

        @pytest.fixture
        def prairielearn_backend():
            return object()

        @pytest.fixture
        def harness_config():
            return DEFAULT_CONFIG

        def test_matching_error(tmp_path, request):
            question = tmp_path / "questions" / "example"
            question.mkdir(parents=True)
            (question / "info.json").write_text("{}")
            (question / ".question-e2e.json").write_text(json.dumps({
                "expected_errors": {
                    "grade": [{
                        "match": "^known failure$",
                        "reason": "upstream issue",
                    }],
                },
            }))

            def fail(_harness, _seed):
                raise HarnessError("known failure")

            _run_check(
                (QuestionCase(question, tmp_path), 0), request, "grade", fail
            )
        """
    )

    result = pytester.runpytest("-p", "prairielearn_e2e.pytest_plugin", "-rx")

    result.assert_outcomes(xfailed=1)
    assert "expected upstream error: upstream issue" in result.stdout.str()


def test_serial_expected_error_audit_is_suppressed_after_a_test_failure(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        def test_unrelated_failure(expected_error_audit):
            expected_error_audit.require(
                question="chapter/example",
                method="grade",
                config_path="questions/chapter/example/.question-e2e.json",
            )
            assert False
        """
    )

    result = pytester.runpytest("-p", "prairielearn_e2e.pytest_plugin")

    result.assert_outcomes(failed=1)
    assert "Expected upstream error was not observed" not in result.stdout.str()


def _native_context(
    output: io.StringIO, *, quiet: int = 0, verbose: int = 0, terminal: bool = False
) -> CliContext:
    console = Console(file=output, force_terminal=terminal, width=120)
    return CliContext(
        quiet=quiet,
        verbose=verbose,
        console=console,
        error_console=console,
    )


def test_native_reporter_renders_normalized_outcomes_without_pytest_ui(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        import warnings
        import pytest

        def test_pass():
            print("passing capture stays hidden")

        def test_fail():
            print("captured failure")
            assert 1 == 2

        @pytest.mark.skip(reason="not available")
        def test_skip():
            pass

        @pytest.mark.xfail(reason="known")
        def test_xfail():
            assert False

        @pytest.mark.xfail(reason="unexpected")
        def test_xpass():
            pass

        def test_warning():
            warnings.warn("native warning", UserWarning)
        """
    )
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        plugins=[NativeReporter(_native_context(output))]
    )

    assert result.ret == pytest.ExitCode.TESTS_FAILED
    rendered = output.getvalue()
    assert "Running 6 tests" in rendered
    assert "captured failure" in rendered
    assert "passing capture stays hidden" not in rendered
    assert "native warning" in rendered
    assert "1 failed, 2 passed, 1 skipped, 1 xfailed, 1 xpassed" in rendered
    assert "test session starts" not in rendered
    assert "collected 6 items" not in rendered
    assert "\r" not in rendered


def test_native_reporter_separates_manual_and_noteworthy_skips(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        import pytest
        from prairielearn_e2e.reporting import (
            MANUAL_OUTCOME_SUBTYPE,
            OUTCOME_SUBTYPE_ATTR,
        )

        def test_manual(request):
            setattr(request.node, OUTCOME_SUBTYPE_ATTR, MANUAL_OUTCOME_SUBTYPE)
            pytest.skip("question is configured for manual grading")

        def test_unsupported():
            pytest.skip("optional question support is unavailable")
        """
    )
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        plugins=[pytest_plugin, NativeReporter(_native_context(output, verbose=1))]
    )

    assert result.ret == pytest.ExitCode.OK
    rendered = output.getvalue()
    assert (
        "MANUAL test_native_reporter_separates_manual_and_noteworthy_skips.py::test_manual"
        in rendered
    )
    assert (
        "SKIPPED  test_native_reporter_separates_manual_and_noteworthy_skips.py::test_manual"
        not in rendered
    )
    assert (
        "SKIPPED  "
        "test_native_reporter_separates_manual_and_noteworthy_skips.py::test_unsupported"
        " — optional question support is unavailable"
    ) in rendered
    assert "1 skipped, 1 manual; combined test time:" in rendered


def test_native_reporter_uses_question_source_locations(
    pytester: pytest.Pytester,
) -> None:
    question = pytester.path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    (question / "server.py").write_text(
        "def helper():\n"
        "    raise RuntimeError('boom')\n"
        "\n"
        "def grade(data):\n"
        "    helper()\n",
        encoding="utf-8",
    )
    pytester.makepyfile(
        """
        import pytest

        def run_grade(question_variant):
            question, _seed = question_variant
            path = question.directory / "server.py"
            namespace = {}
            exec(compile(path.read_text(), path, "exec"), namespace)
            namespace["grade"]({})

        @pytest.mark.grade
        def test_failure(question_variant):
            run_grade(question_variant)

        @pytest.mark.grade
        def test_expected_failure(question_variant):
            try:
                run_grade(question_variant)
            except RuntimeError:
                pytest.xfail("known failure")

        @pytest.mark.grade
        def test_skip(question_variant):
            pytest.skip("not supported")
        """
    )
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        "--course-root",
        str(pytester.path),
        "--question-path",
        "questions/example",
        "--seed-count",
        "1",
        plugins=[pytest_plugin, NativeReporter(_native_context(output))],
    )

    assert result.ret == pytest.ExitCode.TESTS_FAILED
    rendered = output.getvalue()
    exact = "questions/example/server.py:2 — grade [seed=0]"
    declaration = "questions/example/server.py:4 — grade [seed=0]"
    assert f"FAILED   {exact}" in rendered
    assert f"XFAILED  {exact}" in rendered
    assert f"SKIPPED  {declaration}" in rendered
    assert ".venv/lib/python" not in rendered


def test_native_reporter_falls_back_to_question_metadata(
    pytester: pytest.Pytester,
) -> None:
    question = pytester.path / "questions" / "without-server"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.grade
        def test_skip(question_variant):
            pytest.skip("not supported")
        """
    )
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        "--course-root",
        str(pytester.path),
        "--question-path",
        "questions/without-server",
        plugins=[pytest_plugin, NativeReporter(_native_context(output))],
    )

    assert result.ret == pytest.ExitCode.OK
    assert "SKIPPED  questions/without-server/info.json [seed=0]" in output.getvalue()


def test_native_reporter_indexes_reports_during_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeProgress:
        def update(self, *args: object, **kwargs: object) -> None:
            pass

    output = io.StringIO()
    reporter = NativeReporter(_native_context(output))
    nodeids = [f"test_scale.py::test_{index}" for index in range(100)]
    reporter.nodeids = list(nodeids)
    reporter.nodeid_set = set(nodeids)
    reporter.variant_totals.update(nodeids)
    reporter.progress = cast(Any, FakeProgress())
    reporter.progress_task = cast(Any, 1)
    item_result_calls = 0
    real_item_result = reporting._item_result

    def counted_item_result(nodeid: str, phases: Any) -> reporting.ItemResult:
        nonlocal item_result_calls
        item_result_calls += 1
        return real_item_result(nodeid, phases)

    monkeypatch.setattr(reporting, "_item_result", counted_item_result)

    for nodeid in nodeids:
        for when in ("setup", "call", "teardown"):
            reporter.pytest_runtest_logreport(
                pytest.TestReport(
                    nodeid=nodeid,
                    location=("test_scale.py", 1, nodeid),
                    keywords={},
                    outcome="passed",
                    longrepr=None,
                    when=when,
                )
            )

    assert item_result_calls == len(nodeids)
    assert reporter.outcome_counts == {"passed": len(nodeids)}
    assert reporter._progress_description() == "Tests 100/100 — 100 passed"
    assert item_result_calls == len(nodeids)


def test_native_reporter_retains_terminal_apis_and_external_summaries(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile("def test_pass(): pass")
    pytester.makeconftest(
        """
        def pytest_sessionstart(session):
            reporter = session.config.pluginmanager.get_plugin("terminalreporter")
            assert reporter is not None
            assert session.config.get_terminal_writer() is reporter._tw

        def pytest_terminal_summary(terminalreporter):
            terminalreporter.write_line("custom terminal summary")
        """
    )
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        "--durations=1",
        "--durations-min=0",
        plugins=[NativeReporter(_native_context(output))],
    )

    assert result.ret == pytest.ExitCode.OK
    rendered = output.getvalue()
    assert "custom terminal summary" in rendered
    assert "slowest 1 durations" in rendered
    assert "test session starts" not in rendered
    assert "collected 1 item" not in rendered


def test_native_reporter_always_shows_random_fuzz_seed_replay(
    monkeypatch: pytest.MonkeyPatch, pytester: pytest.Pytester
) -> None:
    monkeypatch.setattr(pytest_plugin.secrets, "randbits", lambda bits: 12345)
    pytester.makepyfile("def test_pass(): pass")
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        "--question-path",
        "questions/example",
        "--fuzz-seeds",
        plugins=[pytest_plugin, NativeReporter(_native_context(output))],
    )

    assert result.ret == pytest.ExitCode.OK
    rendered = output.getvalue()
    assert "E2E fuzz seed: 12345" in rendered
    assert "Replay with: pl-e2e-test run --fuzz-seed 12345" in rendered


def test_native_reporter_double_quiet_is_silent_on_success(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile("def test_pass(): pass")
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        plugins=[NativeReporter(_native_context(output, quiet=2))]
    )

    assert result.ret == pytest.ExitCode.OK
    assert output.getvalue() == ""


def test_native_reporter_double_verbose_shows_all_capture(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        def test_pass():
            print("visible verbose capture")
        """
    )
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        plugins=[NativeReporter(_native_context(output, verbose=2))]
    )

    assert result.ret == pytest.ExitCode.OK
    rendered = output.getvalue()
    assert "PASSED" in rendered
    assert "visible verbose capture" in rendered


def test_native_reporter_handles_empty_selection(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile("def test_pass(): pass")
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        "-k",
        "does-not-exist",
        plugins=[NativeReporter(_native_context(output))],
    )

    assert result.ret == pytest.ExitCode.NO_TESTS_COLLECTED
    rendered = output.getvalue()
    assert "Running 0 tests" in rendered
    assert "no tests ran" in rendered
    assert "pytest exited with status" not in rendered


def test_native_reporter_renders_collection_errors(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile("def test_broken(:\n    pass")
    output = io.StringIO()

    result = pytester.runpytest_inprocess(
        plugins=[NativeReporter(_native_context(output))]
    )

    assert result.ret == pytest.ExitCode.INTERRUPTED
    rendered = output.getvalue()
    assert "SyntaxError" in rendered
    assert "ERROR" in rendered
    assert "test session starts" not in rendered
