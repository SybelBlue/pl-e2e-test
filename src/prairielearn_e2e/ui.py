"""Shared terminal presentation for the :mod:`prairielearn_e2e` CLI."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Literal

from cyclopts.help import HelpPanel
from rich.console import Console, ConsoleOptions, RenderableType
from rich.table import Table
from rich.text import Text

ColorChoice = Literal["auto", "always", "never"]


def _forced_color() -> bool:
    return any(
        os.environ.get(name, "") not in {"", "0"}
        for name in ("FORCE_COLOR", "CLICOLOR_FORCE")
    )


def make_console(*, color: ColorChoice = "auto", stderr: bool = False) -> Console:
    """Create a Rich console with uv-compatible color environment handling."""

    if color == "never":
        no_color = True
        force_terminal: bool | None = False
    elif color == "always":
        no_color = False
        force_terminal = True
    elif os.environ.get("NO_COLOR"):
        no_color = True
        force_terminal = False
    elif _forced_color():
        no_color = False
        force_terminal = True
    else:
        no_color = False
        force_terminal = None
    return Console(
        stderr=stderr,
        force_terminal=force_terminal,
        color_system="standard" if force_terminal else "auto",
        no_color=no_color,
        highlight=False,
    )


@dataclass(slots=True)
class CliContext:
    """Output policy shared by every command in one invocation."""

    color: ColorChoice = "auto"
    quiet: int = 0
    verbose: int = 0
    console: Console | None = None
    error_console: Console | None = None

    def __post_init__(self) -> None:
        if self.console is None:
            self.console = make_console(color=self.color)
        if self.error_console is None:
            self.error_console = make_console(color=self.color, stderr=True)

    @property
    def out(self) -> Console:
        assert self.console is not None
        return self.console

    @property
    def err(self) -> Console:
        assert self.error_console is not None
        return self.error_console

    def error(self, message: str, *, tip: str | None = None) -> None:
        self.err.print(Text.assemble(("error: ", "bold red"), message), soft_wrap=True)
        if tip:
            self.err.print()
            self.err.print(Text.assemble(("  tip: ", "bold cyan"), tip), soft_wrap=True)

    def global_arguments(self) -> list[str]:
        """Return canonical global flags for a re-executed child command."""

        arguments = ["--color", self.color]
        if self.quiet:
            arguments.append("-" + "q" * self.quiet)
        if self.verbose:
            arguments.append("-" + "v" * self.verbose)
        return arguments


class UvHelpFormatter:
    """Render Cyclopts help panels as compact, unboxed uv-style sections."""

    def render_usage(
        self, console: Console, options: ConsoleOptions, usage: Any
    ) -> None:
        del options
        if not usage:
            return
        if isinstance(usage, Text):
            value = usage.copy()
            value.rstrip()
        else:
            value = Text(str(usage).strip())
        if value.plain.startswith("Usage:"):
            console.print(value)
        else:
            console.print(Text.assemble(("Usage: ", "bold"), value))
        console.print()

    def render_description(
        self, console: Console, options: ConsoleOptions, description: Any
    ) -> None:
        del options
        if description:
            console.print(description)
            console.print()

    def __call__(
        self, console: Console, options: ConsoleOptions, panel: HelpPanel
    ) -> None:
        del options
        entries = [entry for entry in panel.entries if entry.display_labels]
        if not entries:
            return
        console.print(str(panel.title) + ":", style="bold")
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold cyan", no_wrap=True)
        table.add_column()
        table.add_column(style="grey58")
        for entry in entries:
            labels = entry.display_labels_with_metavar
            name = ", ".join(labels)
            description: RenderableType = entry.description or ""
            metadata: list[str] = []
            if entry.choices:
                metadata.append("possible values: " + ", ".join(entry.choices))
            if entry.default is not None:
                metadata.append(f"default: {entry.default}")
            if entry.required:
                metadata.append("required")
            annotation = "[" + "; ".join(metadata) + "]" if metadata else ""
            table.add_row(name, description, annotation)
        console.print(table)
        console.print()


def split_error_tip(message: str) -> tuple[str, str | None]:
    """Separate Cyclopts' inline suggestion into an uv-like tip line."""

    marker = " Did you mean "
    if marker not in message:
        return message, None
    error, suggestion = message.split(marker, 1)
    return error.rstrip("."), "Did you mean " + suggestion
