"""Run the installed PrairieLearn question lifecycle test suite."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .errors import HarnessError
from .runtime import bootstrap_command


def run_tests(
    arguments: Sequence[str], *, course_root: str | Path | None = None
) -> int:
    """Run the installed lifecycle cases with ordinary pytest arguments."""

    root = Path(course_root or Path.cwd()).resolve()
    forwarded = list(arguments)
    has_course_root = any(
        argument == "--course-root" or argument.startswith("--course-root=")
        for argument in forwarded
    )
    command = (
        forwarded if has_course_root else ["--course-root", os.fspath(root), *forwarded]
    )
    if not any(argument in {"-h", "--help"} for argument in forwarded):
        try:
            status = bootstrap_command(command, arguments=command, course_root=root)
        except (HarnessError, OSError, TypeError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 4
        if status is not None:
            return status

    import pytest

    from . import pytest_plugin

    test_module = Path(__file__).with_name("question_tests.py").resolve()
    pytest_arguments = [os.fspath(test_module), "--course-root", os.fspath(root)]
    pytest_arguments.extend(forwarded)
    return pytest.main(pytest_arguments, plugins=[pytest_plugin])


def main(argv: Sequence[str] | None = None) -> int:
    return run_tests(sys.argv[1:] if argv is None else argv)
