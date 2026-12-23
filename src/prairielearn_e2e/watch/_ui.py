"""Terminal dashboard for refactor watch mode."""

from __future__ import annotations

import threading
import traceback
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, RichLog, Static

if TYPE_CHECKING:
    from ._engine import WatchEngine, WatchEvent, WatchRow


class ConfirmBaseline(ModalScreen[bool]):
    BINDINGS: ClassVar = [
        Binding("y", "confirm", "Replace baseline"),
        Binding("n,escape", "cancel", "Cancel"),
    ]

    CSS = """
    ConfirmBaseline { align: center middle; }
    #confirmation { width: 60; height: 7; padding: 1 2; border: round yellow; background: $surface; }
    """

    def compose(self) -> ComposeResult:
        yield Static(
            "Replace the current baseline with today's values?\n"
            "Existing before/after diffs will be cleared.\n\nPress y to replace or n to cancel.",
            id="confirmation",
        )

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class WatchApp(App[int]):
    TITLE = "PrairieLearn refactor watch"
    BINDINGS: ClassVar = [
        Binding("r", "rerun", "Rerun all"),
        Binding("b", "baseline", "New baseline"),
        Binding("d", "diff", "Focus diff"),
        Binding("q", "quit_watch", "Quit"),
    ]

    CSS = """
    Screen { layout: vertical; }
    #summary { height: 3; padding: 0 1; background: $panel; }
    #body { height: 1fr; }
    #results-pane { width: 45%; border: round $accent; }
    #diff-pane { width: 55%; border: round $accent; }
    #results { height: 1fr; }
    #diff { height: 1fr; }
    .pane-label { height: 1; padding: 0 1; text-style: bold; }
    """

    def __init__(self, engine: WatchEngine) -> None:
        super().__init__()
        self.engine = engine
        self.rows: dict[str, WatchRow] = {}
        self.worker: threading.Thread | None = None
        self.result_code = 0

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(
            f"Master seed {self.engine.master_seed}  |  "
            f"{self.engine.seed_count} generated seeds/question  |  "
            f"{self.engine.jobs} jobs\nEstablishing baseline…",
            id="summary",
        )
        with Horizontal(id="body"):
            with Vertical(id="results-pane"):
                yield Static("Changed and failed seeds", classes="pane-label")
                yield DataTable(id="results", cursor_type="row")
            with Vertical(id="diff-pane"):
                yield Static("Before / after", classes="pane-label")
                yield RichLog(id="diff", wrap=False, highlight=False)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#results", DataTable)
        table.add_columns("Status", "Question", "Seed", "Detail")

        def work() -> None:
            try:
                self.result_code = self.engine.run(
                    lambda event: self.call_from_thread(self.receive_event, event)
                )
            except Exception:  # noqa: BLE001 - surface engine failures in the TUI
                self.result_code = 2
                self.call_from_thread(self.receive_error, traceback.format_exc())
            finally:
                self.call_from_thread(self.exit, self.result_code)

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def receive_error(self, detail: str) -> None:
        self.query_one("#summary", Static).update("Watch mode failed")
        self.query_one("#diff", RichLog).write(detail)

    def receive_event(self, event: WatchEvent) -> None:
        summary = self.query_one("#summary", Static)
        if event.kind == "progress":
            summary.update(
                f"Master seed {self.engine.master_seed}  |  "
                f"Checking {event.completed}/{event.total} seed variants  |  "
                f"{self.engine.jobs} jobs"
            )
            return
        if event.kind == "notice":
            summary.update(event.message)
            return
        report = event.report
        if report is None:
            return
        summary.update(
            f"Checked {report.total} seeds in {report.elapsed:.1f}s  |  "
            f"{report.unchanged} unchanged  {report.baselined} baselined this batch\n"
            f"Current: {report.shifted} shifted  {report.errors} errors  "
            f"{report.skipped} skipped  {report.unbaselined} unbaselined  |  "
            f"Trigger: {', '.join(report.trigger)}"
        )
        table = self.query_one("#results", DataTable)
        table.clear()
        self.rows.clear()
        for index, row in enumerate(report.rows):
            if row.status not in {"shifted", "error", "new"}:
                continue
            key = str(index)
            self.rows[key] = row
            table.add_row(
                row.status.upper(),
                row.qid,
                "" if row.seed is None else str(row.seed),
                row.detail.splitlines()[-1] if row.detail else "",
                key=key,
            )
        if self.rows:
            table.move_cursor(row=0)
            self._show_row(next(iter(self.rows)))
        else:
            self.query_one("#diff", RichLog).clear()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._show_row(str(event.row_key.value))

    def _show_row(self, key: str) -> None:
        row = self.rows.get(key)
        if row is None:
            return
        log = self.query_one("#diff", RichLog)
        log.clear()
        log.write(
            f"{row.qid}" + (f" [seed={row.seed}]" if row.seed is not None else "")
        )
        if row.status == "error":
            log.write(row.detail)
            return
        if row.status == "new":
            log.write(row.detail)
            return
        for drift in row.drifts:
            if drift.paths:
                log.write("Changed data paths: " + ", ".join(drift.paths[:20]))
            for line in drift.unified_diff().splitlines():
                style = (
                    "green"
                    if line.startswith("+") and not line.startswith("+++")
                    else "red"
                    if line.startswith("-") and not line.startswith("---")
                    else ""
                )
                log.write(Text(line, style=style))

    def action_rerun(self) -> None:
        self.engine.command("rerun")

    def action_baseline(self) -> None:
        def chosen(confirmed: bool | None) -> None:
            if confirmed:
                self.engine.command("rebaseline")

        self.push_screen(ConfirmBaseline(), chosen)

    def action_diff(self) -> None:
        self.query_one("#diff", RichLog).focus()

    def action_quit_watch(self) -> None:
        self.engine.command("quit")
        self.query_one("#summary", Static).update("Stopping after current checks…")


def run_tui(engine: WatchEngine) -> int:
    app = WatchApp(engine)
    result = app.run()
    if app.worker is not None:
        app.worker.join()
    return result if isinstance(result, int) else app.result_code
