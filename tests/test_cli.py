from __future__ import annotations

import io
import sys
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path

import pytest

from prairielearn_e2e import (
    cli,
    fuzz,
    instances,
    parallel,
    regression,
    reporting,
    runner,
    runtime,
)
from prairielearn_e2e import watch as watch_module
from prairielearn_e2e.ui import make_console


def test_bare_invocation_prints_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main([]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert "Usage: pl-e2e-test COMMAND [OPTIONS]" in captured.out
    for command in (
        "run",
        "diff",
        "watch",
        "parallel",
        "add-seed",
        "reports",
        "instances",
        "version",
        "cache",
        "help",
    ):
        assert command in captured.out


@pytest.mark.parametrize("flag", ["-V", "--version"])
def test_distribution_version_is_a_global_information_flag(
    flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([flag]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"pl-e2e-test {version('pl-e2e-test')}\n"
    assert captured.err == ""


def test_project_version_reads_configuration_without_resolving_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pl-e2e-test]\nprairielearnVersion = "release"\n',
        encoding="utf-8",
    )

    assert cli.main(["version", "--course-root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "prairielearn release\n"


def test_nested_help_uses_the_unified_command_tree(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["help", "parallel", "run"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "Usage: pl-e2e-test parallel run [OPTIONS]" in captured.out
    assert "--shard-count" in captured.out


def test_unknown_command_has_uv_style_error_and_suggestion(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["rn"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Unknown command" in captured.err
    assert 'tip: Did you mean "run"?' in captured.err
    assert "Usage:" in captured.err


def test_native_and_pytest_arguments_are_separated_exactly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], tuple[str, ...], Path | None]] = []

    def fake_run(
        arguments: list[str] | tuple[str, ...],
        *,
        pytest_args: tuple[str, ...],
        course_root: Path | None,
        context: object,
    ) -> int:
        del context
        calls.append((list(arguments), pytest_args, course_root))
        return 7

    monkeypatch.setattr(runner, "run_tests", fake_run)

    assert (
        cli.main(
            [
                "run",
                "--course-root",
                str(tmp_path),
                "--question-path",
                "questions/example",
                "--",
                "-m",
                "render",
                "-x",
            ]
        )
        == 7
    )
    assert calls == [
        (
            [
                "--course-root",
                str(tmp_path),
                "--seed-count",
                "3",
                "--question-path",
                "questions/example",
            ],
            ("-m", "render", "-x"),
            tmp_path,
        )
    ]


def test_watch_options_reach_the_module(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(runtime, "bootstrap_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        watch_module,
        "run_watch",
        lambda **kwargs: calls.append(kwargs) or 7,
    )

    assert (
        cli.main(
            [
                "watch",
                "--course-root",
                str(tmp_path),
                "--question-path",
                "questions/example",
                "--watch",
                "questions/**/*.py",
                "--watch",
                "serverFilesCourse/**",
                "--seed-count",
                "5",
                "--fuzz-seed",
                "123",
                "--jobs",
                "2",
                "--no-ignore-whitespace",
                "--exit-on-drift",
            ]
        )
        == 7
    )
    assert len(calls) == 1
    assert calls[0]["course_root"] == tmp_path
    assert calls[0]["question_paths"] == (Path("questions/example"),)
    assert calls[0]["watch_patterns"] == ("questions/**/*.py", "serverFilesCourse/**")
    assert calls[0]["seed_count"] == 5
    assert calls[0]["fuzz_seed"] == 123
    assert calls[0]["jobs"] == 2
    assert calls[0]["ignore_whitespace"] is False
    assert calls[0]["exit_on_drift"] is True


@pytest.mark.parametrize(
    ("entrypoint", "command"),
    [
        (fuzz.main, "diff"),
        (parallel.main, "parallel"),
        (regression.main, "add-seed"),
        (instances.main, "instances"),
        (reporting.main, "reports"),
    ],
)
def test_compatibility_mains_use_process_arguments_only_for_none(
    monkeypatch: pytest.MonkeyPatch,
    entrypoint: Callable[[list[str] | None], int],
    command: str,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(sys, "argv", ["legacy-entrypoint", "--example"])
    monkeypatch.setattr(cli, "main", lambda arguments: calls.append(arguments) or 7)

    assert entrypoint(None) == 7
    assert entrypoint([]) == 7
    assert calls == [[command, "--example"], [command]]


def test_pytest_argument_without_boundary_is_a_cli_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["run", "-k", "sample"]) == 2
    assert "pytest arguments must follow `--`" in capsys.readouterr().err


@pytest.mark.parametrize("seed_count", ["0", str(2**32 + 1)])
def test_diff_seed_count_bounds_are_validated_once_at_the_argument_builder(
    seed_count: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["diff", "--seed-count", seed_count]) == 2
    assert "--seed-count must be between 1 and 4294967296" in capsys.readouterr().err


@pytest.mark.parametrize(
    "pytest_option",
    ["-q", "-vv", "-xq", "--tb=short", "-rA", "--color=yes", "-s"],
)
def test_pytest_presentation_options_point_to_native_flags(
    pytest_option: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--", pytest_option]) == 2
    error = capsys.readouterr().err
    assert "pytest presentation option" in error
    assert "global --quiet, --verbose, and --color" in error


@pytest.mark.parametrize(
    "pytest_option",
    [
        "-pno:randomly",
        "-Wignore::DeprecationWarning",
        "-kslow",
        "-oconsole_output_style=classic",
    ],
)
def test_pytest_options_with_presentation_letters_are_forwarded(
    monkeypatch: pytest.MonkeyPatch, pytest_option: str
) -> None:
    forwarded: list[tuple[str, ...]] = []

    def fake_run(
        arguments: list[str],
        *,
        pytest_args: tuple[str, ...],
        course_root: Path | None,
        context: object,
    ) -> int:
        del arguments, course_root, context
        forwarded.append(pytest_args)
        return 0

    monkeypatch.setattr(runner, "run_tests", fake_run)

    assert cli.main(["run", "--", pytest_option]) == 0
    assert forwarded == [(pytest_option,)]


@pytest.mark.parametrize("pytest_option", ["--help", "--version"])
def test_explicit_pytest_information_flags_do_not_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
    pytest_option: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_bootstrap(*args: object, **kwargs: object) -> None:
        raise AssertionError("bootstrap must not be called")

    monkeypatch.setattr(runner, "bootstrap_command", fail_bootstrap)

    assert cli.main(["run", "--", pytest_option]) == 0
    output = capsys.readouterr().out
    assert "pytest" in output.lower()


def test_quiet_and_verbose_are_mutually_exclusive(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["run", "-q", "-v"]) == 2
    assert "cannot be used together" in capsys.readouterr().err


def test_invalid_global_value_does_not_show_run_migration_tip(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["--color", "invalid", "run"]) == 2
    error = capsys.readouterr().err
    assert "Choose from" in error
    assert "Test runs now require" not in error


def test_help_color_policy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert cli.main(["--color", "always", "--help"]) == 0
    assert "\x1b[" in capsys.readouterr().out

    assert cli.main(["--color", "never", "--help"]) == 0
    assert "\x1b[" not in capsys.readouterr().out

    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.main(["--color", "always", "--help"]) == 0
    assert "\x1b[" in capsys.readouterr().out

    assert cli.main(["--color", "auto", "--help"]) == 0
    assert "\x1b[" not in capsys.readouterr().out

    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert cli.main(["--color", "auto", "--help"]) == 0
    assert "\x1b[" in capsys.readouterr().out

    assert cli.main(["--color", "never", "--help"]) == 0
    assert "\x1b[" not in capsys.readouterr().out


def test_no_color_preserves_terminal_interactivity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class TtyBuffer(io.StringIO):
        def isatty(self) -> bool:
            return True

    output = TtyBuffer()
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setenv("NO_COLOR", "1")

    console = make_console()
    console.print("plain", style="red")

    assert console.is_terminal
    assert output.getvalue() == "plain\n"
