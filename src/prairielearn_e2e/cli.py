"""Top-level command dispatch for the ``pl-e2e-test`` console script."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from importlib.metadata import version

from . import fuzz, parallel, regression, reporting, runner

_SUBCOMMANDS = {
    "diff": fuzz.main,
    "parallel": parallel.main,
    "add-seed": regression.main,
    "reports": reporting.main,
}

_TOP_LEVEL_HELP = """\
usage: pl-e2e-test [COMMAND] [ARGS...]

With no COMMAND, runs the installed PrairieLearn question lifecycle test
suite; any arguments (pytest options, --question-path, --seed-count, ...)
are passed straight through to pytest.

Commands:
  parallel    run local shards and merge their results
  diff        fuzz questions changed between two Git refs
  add-seed    record a concrete regression seed for a question
  reports     merge parallel shard reports into one terminal/JUnit report
  version     show the installed pl-e2e-test version
  help        show this message, or `pl-e2e-test help COMMAND` for one command
"""


def _version_command(_argv: Sequence[str]) -> int:
    print(f"pl-e2e-test {version('pl-e2e-test')}")
    return 0


def _help_command(argv: Sequence[str]) -> int:
    if argv and argv[0] in _SUBCOMMANDS:
        return _SUBCOMMANDS[argv[0]](["--help"])
    print(_TOP_LEVEL_HELP, end="")
    return 0


_COMMANDS = {**_SUBCOMMANDS, "version": _version_command, "help": _help_command}


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] in _COMMANDS:
        return _COMMANDS[arguments[0]](arguments[1:])
    return runner.main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
