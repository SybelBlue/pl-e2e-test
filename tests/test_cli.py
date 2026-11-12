from __future__ import annotations

from collections.abc import Sequence
from importlib.metadata import version

import pytest

from prairielearn_e2e import cli


def _stub(calls: list[Sequence[str]], result: int = 0):
    def _main(argv: Sequence[str]) -> int:
        calls.append(list(argv))
        return result

    return _main


@pytest.mark.parametrize(
    "command", ["diff", "add-seed", "reports", "parallel", "instances"]
)
def test_dispatches_known_commands_to_their_module(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    calls: list[Sequence[str]] = []
    monkeypatch.setitem(cli._COMMANDS, command, _stub(calls, result=3))

    assert cli.main([command, "--example", "value"]) == 3
    assert calls == [["--example", "value"]]


def test_no_command_falls_through_to_the_test_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Sequence[str]] = []
    monkeypatch.setattr(cli, "_run", _stub(calls))

    assert cli.main(["--question-path", "questions/example", "-k", "sample"]) == 0
    assert calls == [["--question-path", "questions/example", "-k", "sample"]]


def test_bare_invocation_falls_through_to_the_test_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Sequence[str]] = []
    monkeypatch.setattr(cli, "_run", _stub(calls))

    assert cli.main([]) == 0
    assert calls == [[]]


def test_version_command_prints_the_installed_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out == f"pl-e2e-test {version('pl-e2e-test')}\n"


def test_help_command_with_no_argument_prints_top_level_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["help"]) == 0
    out = capsys.readouterr().out
    assert "Commands:" in out
    for command in (
        "diff",
        "add-seed",
        "reports",
        "parallel",
        "instances",
        "version",
        "help",
    ):
        assert command in out


def test_help_command_delegates_to_a_known_subcommand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Sequence[str]] = []
    monkeypatch.setitem(cli._SUBCOMMANDS, "diff", _stub(calls))

    assert cli.main(["help", "diff"]) == 0
    assert calls == [["--help"]]


def test_help_command_with_unknown_argument_prints_top_level_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["help", "not-a-command"]) == 0
    assert "Commands:" in capsys.readouterr().out
