"""Top-level command dispatch for the ``pl-e2e-test`` console script."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from importlib import import_module
from importlib.metadata import version


def _module_main(module_name: str, argv: Sequence[str]) -> int:
    module = import_module(f".{module_name}", __package__)
    return module.main(argv)


def _diff(argv: Sequence[str]) -> int:
    return _module_main("fuzz", argv)


def _parallel(argv: Sequence[str]) -> int:
    return _module_main("parallel", argv)


def _add_seed(argv: Sequence[str]) -> int:
    return _module_main("regression", argv)


def _reports(argv: Sequence[str]) -> int:
    return _module_main("reporting", argv)


def _instances(argv: Sequence[str]) -> int:
    return _module_main("instances", argv)


def _run(argv: Sequence[str]) -> int:
    return _module_main("runner", argv)


_SUBCOMMANDS = {
    "diff": _diff,
    "parallel": _parallel,
    "add-seed": _add_seed,
    "reports": _reports,
    "instances": _instances,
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
  instances   show configured, installed, cached, and local PrairieLearn revisions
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
    return _run(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
