"""Run the installed PrairieLearn question lifecycle test suite."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .errors import HarnessError
from .runtime import bootstrap_command
from .ui import CliContext


def run_tests(
    arguments: Sequence[str],
    *,
    pytest_args: Sequence[str] = (),
    course_root: str | Path | None = None,
    context: CliContext | None = None,
) -> int:
    """Run the installed lifecycle cases with ordinary pytest arguments."""

    root = Path(course_root or Path.cwd()).resolve()
    ui = context or CliContext()
    forwarded = list(arguments)
    has_course_root = any(
        argument == "--course-root" or argument.startswith("--course-root=")
        for argument in forwarded
    )
    command = (
        forwarded if has_course_root else ["--course-root", os.fspath(root), *forwarded]
    )
    pytest_forwarded = list(pytest_args)
    pytest_information = any(
        argument in {"-h", "--help", "--version"} for argument in pytest_forwarded
    )
    if not pytest_information:
        try:
            status = bootstrap_command(
                [
                    *ui.global_arguments(),
                    "run",
                    *command,
                    "--",
                    *pytest_forwarded,
                ],
                arguments=command,
                course_root=root,
            )
        except (HarnessError, OSError, TypeError, ValueError) as exc:
            ui.error(str(exc))
            return 4
        if status is not None:
            return status

    import pytest

    from . import pytest_plugin
    from .reporting import NativeReporter

    test_module = Path(__file__).with_name("question_tests.py").resolve()
    pytest_arguments = [os.fspath(test_module), "--course-root", os.fspath(root)]
    pytest_arguments.extend(forwarded)
    pytest_arguments.extend(pytest_forwarded)
    plugins: list[object] = [pytest_plugin]
    native_reporter: NativeReporter | None = None
    if not pytest_information:
        native_reporter = NativeReporter(ui)
        plugins.append(native_reporter)
    status = pytest.main(pytest_arguments, plugins=plugins)
    if native_reporter is not None and native_reporter.interrupted:
        return 130
    return int(status)


def main(argv: Sequence[str] | None = None) -> int:
    """Compatibility wrapper around the unified Cyclopts application."""

    from .cli import main as cli_main

    return cli_main(["run", *(sys.argv[1:] if argv is None else argv)])
