"""Small helpers for inspecting already-tokenized command-line options."""

from __future__ import annotations

from collections.abc import Collection, Sequence


def scan_options(arguments: Sequence[str], names: Collection[str]) -> dict[str, str]:
    """Return the last value for each named option before the ``--`` boundary."""

    values: dict[str, str] = {}
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token == "--":
            break
        option, separator, inline = token.partition("=")
        if option not in names:
            index += 1
            continue
        if separator:
            values[option] = inline
        else:
            index += 1
            if index >= len(arguments) or arguments[index] == "--":
                raise ValueError(f"argument {option}: expected one argument")
            values[option] = arguments[index]
        index += 1
    return values
