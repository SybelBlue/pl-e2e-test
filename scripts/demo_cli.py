"""Show the pl-e2e-test terminal UX without a course or network access."""

from __future__ import annotations

import os
import sys
import tempfile
import textwrap
from collections.abc import Callable, Sequence
from itertools import count
from pathlib import Path
from typing import cast

import pytest

from prairielearn_e2e import cli
from prairielearn_e2e.parallel import _shard_progress
from prairielearn_e2e.reporting import NativeReporter
from prairielearn_e2e.ui import CliContext, ColorChoice, make_console

type Demo = Callable[[ColorChoice], int]
_CASE_IDS = count()


def _pytest_demo(
    color: ColorChoice,
    source: str,
    *,
    quiet: int = 0,
    verbose: int = 0,
    pytest_args: Sequence[str] = (),
) -> int:
    with tempfile.TemporaryDirectory(prefix="pl-e2e-terminal-demo-") as temporary:
        root = Path(temporary)
        test_file = root / f"test_demo_{next(_CASE_IDS)}.py"
        test_file.write_text(textwrap.dedent(source), encoding="utf-8")
        context = CliContext(color=color, quiet=quiet, verbose=verbose)
        reporter = NativeReporter(context)
        return int(
            pytest.main(
                [
                    os.fspath(test_file),
                    "--rootdir",
                    os.fspath(root),
                    *pytest_args,
                ],
                plugins=[reporter],
            )
        )


def _help(color: ColorChoice) -> int:
    return cli.main(["--color", color, "--help"])


def _cli_error(color: ColorChoice) -> int:
    return cli.main(["--color", color, "rn"])


def _passing(color: ColorChoice) -> int:
    return _pytest_demo(
        color,
        """
        def test_passes():
            print("captured output from a passing test")
        """,
    )


def _mixed(color: ColorChoice) -> int:
    return _pytest_demo(
        color,
        """
        import warnings
        import pytest

        def test_passes():
            print("passing capture is hidden at default verbosity")

        def test_fails():
            print("captured stdout from the failing test")
            assert {"actual": 1} == {"expected": 2}

        @pytest.mark.skip(reason="optional service is unavailable")
        def test_skips():
            pass

        @pytest.mark.xfail(reason="known upstream issue")
        def test_expected_failure():
            assert False

        @pytest.mark.xfail(reason="the upstream issue may be fixed")
        def test_unexpected_pass():
            pass

        def test_warns():
            warnings.warn("example lifecycle warning", UserWarning)
        """,
    )


def _collection_error(color: ColorChoice) -> int:
    return _pytest_demo(
        color,
        """
        def test_broken(:
            pass
        """,
    )


def _empty(color: ColorChoice) -> int:
    return _pytest_demo(
        color,
        """
        def test_passes():
            pass
        """,
        pytest_args=("-k", "does-not-exist"),
    )


def _quiet(color: ColorChoice) -> int:
    return _pytest_demo(
        color,
        """
        def test_passes_silently():
            pass
        """,
        quiet=2,
    )


def _verbose(color: ColorChoice) -> int:
    return _pytest_demo(
        color,
        """
        def test_verbose_capture():
            print("captured output shown by -vv")
        """,
        verbose=2,
    )


def _shards(color: ColorChoice) -> int:
    console = make_console(color=color)
    outcomes = ("passed", "passed", "failed (1)", "passed")
    with _shard_progress(console, len(outcomes), disable=False) as complete:
        for index, outcome in enumerate(outcomes, start=1):
            complete(index, outcome)
    return 1


DEMOS: dict[str, Demo] = {
    "help": _help,
    "cli-error": _cli_error,
    "passing": _passing,
    "mixed": _mixed,
    "collection-error": _collection_error,
    "empty": _empty,
    "quiet": _quiet,
    "verbose": _verbose,
    "shards": _shards,
}


def _arguments(argv: Sequence[str]) -> tuple[ColorChoice, list[str], bool]:
    color: ColorChoice = "auto"
    selected: list[str] = []
    list_only = False
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--list":
            list_only = True
        elif token.startswith("--color="):
            value = token.split("=", 1)[1]
            if value not in {"auto", "always", "never"}:
                raise ValueError("--color must be auto, always, or never")
            color = cast(ColorChoice, value)
        elif token == "--color":
            index += 1
            if index >= len(argv) or argv[index] not in {"auto", "always", "never"}:
                raise ValueError("--color must be followed by auto, always, or never")
            color = cast(ColorChoice, argv[index])
        elif token.startswith("-"):
            raise ValueError(f"unknown option: {token}")
        else:
            selected.append(token)
        index += 1
    return color, selected, list_only


def main(argv: Sequence[str] | None = None) -> int:
    try:
        color, selected, list_only = _arguments(sys.argv[1:] if argv is None else argv)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if list_only:
        print("\n".join(DEMOS))
        return 0
    unknown = [name for name in selected if name not in DEMOS]
    if unknown:
        print(f"error: unknown demo {unknown[0]!r}", file=sys.stderr)
        print(f"available demos: {', '.join(DEMOS)}", file=sys.stderr)
        return 2

    console = make_console(color=color)
    for name in selected or list(DEMOS):
        console.rule(f"demo: {name}", style="bold cyan")
        status = DEMOS[name](color)
        console.print(f"[dim]exit status: {status}[/dim]")
        console.print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
