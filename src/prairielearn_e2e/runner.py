"""Run the installed PrairieLearn question lifecycle test suite."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from . import pytest_plugin


def run_tests(
    arguments: Sequence[str], *, course_root: str | Path | None = None
) -> int:
    """Run the installed lifecycle cases with ordinary pytest arguments."""

    root = Path(course_root or Path.cwd()).resolve()
    test_module = Path(__file__).with_name("question_tests.py").resolve()
    pytest_arguments = [os.fspath(test_module), "--course-root", os.fspath(root)]
    pytest_arguments.extend(arguments)
    return pytest.main(pytest_arguments, plugins=[pytest_plugin])


def main(argv: Sequence[str] | None = None) -> int:
    return run_tests(sys.argv[1:] if argv is None else argv)
