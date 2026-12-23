"""Run local shards in isolated processes and merge their results."""

from __future__ import annotations

import os
import secrets
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import IO

from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn
from rich.text import Text

from ._options import scan_options
from .errors import HarnessError
from .fuzz import (
    DIFF_SELECTION_ENV,
    DiffSelection,
    git_repository_root,
    inherited_diff_selection,
    log_full_question_run,
    parse_diff_references,
    select_diff,
    serialize_diff_selection,
)
from .metadata import ensure_question_schema
from .reporting import ReportError, merge_reports
from .runtime import (
    active_runtime,
    bootstrap_command,
    pin_prairielearn_version,
    resolve_identity,
    runtime_options,
)
from .ui import CliContext


@dataclass
class _Child:
    index: int
    report: Path
    stdout: IO[str]
    stderr: IO[str]
    process: subprocess.Popen[str] | None = None
    returncode: int | None = None
    error: str = ""


@contextmanager
def _shard_progress(
    console: Console, shard_count: int, *, disable: bool
) -> Generator[Callable[[int, bool], None]]:
    """Render one parent-owned aggregate completion bar for child shards."""

    bar = BarColumn(complete_style="green", finished_style="green")
    progress = Progress(
        TextColumn("Shards"),
        bar,
        MofNCompleteColumn(),
        TextColumn("{task.description}"),
        console=console,
        disable=disable,
    )
    completed: set[int] = set()
    passed = 0
    failed = 0
    with progress:
        task = progress.add_task("running", total=shard_count)

        def complete(index: int, succeeded: bool) -> None:
            nonlocal failed, passed

            if index in completed:
                return
            completed.add(index)
            if succeeded:
                passed += 1
            else:
                failed += 1
                bar.complete_style = "red"
                bar.finished_style = "red"
            statuses = [f"{passed} passed"] if passed else []
            if failed:
                statuses.append(f"{failed} failed")
            progress.update(
                task,
                completed=len(completed),
                description=", ".join(statuses),
                refresh=True,
            )

        yield complete


def _arguments(arguments: Sequence[str], command: str) -> tuple[list[str], int | None]:
    arguments = list(arguments)
    for argument in arguments:
        option = argument.split("=", 1)[0]
        if option in {"--shard", "--shard-report", "--junitxml", "--junit-xml"}:
            raise ValueError(f"{option} is managed by the parallel launcher")
        if option == "--course-root":
            raise ValueError(
                "use course_root or the working directory to select a course"
            )
    native = arguments[: arguments.index("--")] if "--" in arguments else arguments
    values = scan_options(native, {"--fuzz-seed"})
    fuzz_seeds = "--fuzz-seeds" in native
    seed: int | None = None
    if "--fuzz-seed" in values:
        try:
            seed = int(values["--fuzz-seed"])
        except ValueError:
            raise ValueError("--fuzz-seed must be an integer") from None
    if seed is None and (command == "diff" or fuzz_seeds):
        seed = secrets.randbits(64)
        arguments.extend(("--fuzz-seed", str(seed)))
    return arguments, seed


def _stop(children: Sequence[_Child]) -> None:
    running = [child.process for child in children if child.process is not None]
    for process in running:
        if process.poll() is None:
            process.terminate()
    deadline = time.monotonic() + 3
    for process in running:
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _diff_selection(
    arguments: Sequence[str], course_root: Path
) -> tuple[DiffSelection, str]:
    base, head = parse_diff_references(arguments)
    repository_root = git_repository_root(course_root)
    inherited = inherited_diff_selection(base, head, repository_root)
    selection = (
        inherited if inherited is not None else select_diff(base, head, repository_root)
    )
    return selection, serialize_diff_selection(selection, base, head, repository_root)


def _needs_schema_preflight(
    command: str,
    arguments: Sequence[str],
    pytest_args: Sequence[str],
    selection: DiffSelection | None,
) -> bool:
    try:
        environment_args = shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))
    except ValueError:
        environment_args = []
    options = [*arguments, *pytest_args, *environment_args]
    if any(option in {"--collect-only", "--co", "--collectonly"} for option in options):
        return False
    if command == "diff":
        return bool(selection and selection.question_paths)
    return any(
        option == "--question-path" or option.startswith("--question-path=")
        for option in options
    )


def run_parallel(
    arguments: Sequence[str],
    *,
    pytest_args: Sequence[str] = (),
    command: str = "run",
    shard_count: int = 6,
    course_root: str | Path | None = None,
    junitxml: str | Path | None = None,
    context: CliContext | None = None,
) -> int:
    """Run and merge local shards; return a CLI status (130 on interruption).

    Invalid launcher options raise ValueError. Relative JUnit paths are resolved
    against course_root. Child output is captured on disk until all shards finish.
    """
    if command not in {"run", "diff"}:
        raise ValueError("command must be run or diff")
    if (
        isinstance(shard_count, bool)
        or not isinstance(shard_count, int)
        or shard_count < 1
    ):
        raise ValueError("shard_count must be a positive integer")
    forwarded, seed = _arguments(arguments, command)
    pytest_forwarded = list(pytest_args)
    ui = context or CliContext()
    root = Path(course_root or Path.cwd()).resolve()
    output_path = None if junitxml is None else Path(junitxml)
    if output_path is not None and not output_path.is_absolute():
        output_path = root / output_path
    bootstrap_arguments = [
        *ui.global_arguments(),
        "parallel",
        command,
        "--course-root",
        os.fspath(root),
        "--shard-count",
        str(shard_count),
    ]
    if output_path is not None:
        bootstrap_arguments.extend(("--junitxml", os.fspath(output_path)))
    bootstrap_arguments.extend(forwarded)
    if pytest_forwarded:
        bootstrap_arguments.extend(("--", *pytest_forwarded))
    selection: DiffSelection | None = None
    selection_environment: str | None = None
    requires_runtime = command != "diff"
    if command == "diff":
        selection, selection_environment = _diff_selection(forwarded, root)
        requires_runtime = bool(selection.question_paths)
        if not requires_runtime and active_runtime() is None:
            identity = resolve_identity(runtime_options(forwarded, course_root=root))
            forwarded = pin_prairielearn_version(forwarded, identity.commit)
    if requires_runtime:
        if selection_environment is None:
            bootstrap_status = bootstrap_command(
                bootstrap_arguments,
                arguments=forwarded,
                course_root=root,
            )
        else:
            bootstrap_status = bootstrap_command(
                bootstrap_arguments,
                arguments=forwarded,
                course_root=root,
                extra_environment={DIFF_SELECTION_ENV: selection_environment},
            )
        if bootstrap_status is not None:
            return bootstrap_status
        if _needs_schema_preflight(command, forwarded, pytest_forwarded, selection):
            try:
                ensure_question_schema(root, active_runtime())
            except HarnessError as exc:
                ui.error(str(exc))
                return 4
    if selection is not None and selection.full_run_files:
        log_full_question_run(selection.full_run_files)
    console = ui.out
    child_invocation = [
        sys.executable,
        "-m",
        "pl_e2e_test",
        "--color",
        "never",
        "-qq",
        command,
        *forwarded,
    ]
    replay_invocation = ["pl-e2e-test", command]
    runtime = active_runtime()
    replay_arguments = (
        list(forwarded)
        if runtime is None
        else pin_prairielearn_version(forwarded, runtime.identity.commit)
    )
    replay_invocation.extend(replay_arguments)
    if pytest_forwarded:
        replay_invocation.extend(("--", *pytest_forwarded))
    if seed is not None and ui.quiet == 0:
        console.print(f"E2E fuzz seed: {seed}", markup=False)
    if ui.quiet == 0:
        console.print(
            f"Replay without sharding: {shlex.join(replay_invocation)}",
            markup=False,
            soft_wrap=True,
        )
    if ui.quiet == 0:
        console.print(f"Running {shard_count} shards in parallel", markup=False)

    with TemporaryDirectory(prefix="pl-e2e-shards-") as temporary, ExitStack() as stack:
        directory = Path(temporary)
        children: list[_Child] = []
        with _shard_progress(
            console,
            shard_count,
            disable=not console.is_terminal or bool(ui.quiet),
        ) as complete_shard:
            try:
                for index in range(1, shard_count + 1):
                    child = _Child(
                        index,
                        directory / f"shard-{index}.pl-e2e-report.json",
                        stack.enter_context(
                            (directory / f"{index}.stdout").open(
                                "w+", encoding="utf-8", errors="replace"
                            )
                        ),
                        stack.enter_context(
                            (directory / f"{index}.stderr").open(
                                "w+", encoding="utf-8", errors="replace"
                            )
                        ),
                    )
                    children.append(child)
                    try:
                        child.process = subprocess.Popen(
                            [
                                *child_invocation,
                                "--shard",
                                f"{index}/{shard_count}",
                                "--shard-report",
                                os.fspath(child.report),
                                "--",
                                *pytest_forwarded,
                            ],
                            cwd=root,
                            env=(
                                {
                                    **os.environ,
                                    DIFF_SELECTION_ENV: selection_environment,
                                }
                                if selection_environment is not None
                                else None
                            ),
                            stdout=child.stdout,
                            stderr=child.stderr,
                            text=True,
                        )
                    except OSError as exc:
                        child.returncode, child.error = 127, str(exc)
                pending = list(children)
                while pending:
                    for child in pending[:]:
                        if child.process is not None:
                            child.returncode = child.process.poll()
                        if child.returncode is None:
                            continue
                        complete_shard(
                            child.index,
                            child.returncode == 0 and child.report.is_file(),
                        )
                        pending.remove(child)
                    if pending:
                        time.sleep(0.05)
            except KeyboardInterrupt:
                console.print("Interrupted; stopping shards.", markup=False)
                return 130
            finally:
                _stop(children)

        for child in children:
            failed = child.returncode != 0 or not child.report.is_file()
            child.stdout.seek(0)
            child.stderr.seek(0)
            stderr = child.stderr.read()
            if failed or stderr:
                console.rule(f"Shard {child.index}: {'failed' if failed else 'notes'}")
                if child.error:
                    console.print(child.error, markup=False)
                if failed:
                    console.print(Text.from_ansi(child.stdout.read().rstrip()))
                if stderr:
                    console.print(Text.from_ansi(stderr.rstrip()))
        output = directory / "results.xml" if output_path is None else output_path
        try:
            if context is None:
                status = merge_reports([child.report for child in children], output)
            else:
                status = merge_reports(
                    [child.report for child in children], output, context=ui
                )
        except (OSError, ReportError) as exc:
            console.print(f"Unable to merge shard reports: {exc}", markup=False)
            return 2
        if status:
            return status
        return next(
            (
                child.returncode if child.returncode > 0 else 128 - child.returncode
                for child in children
                if child.returncode
            ),
            0,
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Compatibility wrapper around the unified Cyclopts application."""

    from .cli import main as cli_main

    return cli_main(["parallel", *(sys.argv[1:] if argv is None else argv)])
