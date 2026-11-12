"""Run local shards in isolated processes and merge their results."""

from __future__ import annotations

import argparse
import os
import secrets
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import IO

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.text import Text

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
from .reporting import ReportError, merge_reports
from .runtime import (
    active_runtime,
    bootstrap_command,
    pin_prairielearn_version,
    resolve_identity,
    runtime_options,
)


@dataclass
class _Child:
    index: int
    report: Path
    stdout: IO[str]
    stderr: IO[str]
    process: subprocess.Popen[str] | None = None
    returncode: int | None = None
    error: str = ""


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
    parser = argparse.ArgumentParser(
        add_help=False, allow_abbrev=False, exit_on_error=False
    )
    parser.add_argument("--fuzz-seed", type=int)
    parser.add_argument("--fuzz-seeds", action="store_true")
    # Parse only the seed options; preserve all forwarded tokens and their order.
    try:
        args, _ = parser.parse_known_args(arguments)
    except argparse.ArgumentError as exc:
        raise ValueError(str(exc)) from exc
    seed = args.fuzz_seed
    if seed is None and (command == "diff" or args.fuzz_seeds):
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


def run_parallel(
    arguments: Sequence[str],
    *,
    command: str = "run",
    shard_count: int = 6,
    course_root: str | Path | None = None,
    junitxml: str | Path | None = None,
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
    root = Path(course_root or Path.cwd()).resolve()
    output_path = None if junitxml is None else Path(junitxml)
    if output_path is not None and not output_path.is_absolute():
        output_path = root / output_path
    bootstrap_arguments = [
        "parallel",
        "--course-root",
        os.fspath(root),
        "--shard-count",
        str(shard_count),
    ]
    if output_path is not None:
        bootstrap_arguments.extend(("--junitxml", os.fspath(output_path)))
    bootstrap_arguments.extend((command, "--", *forwarded))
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
    if selection is not None and selection.full_run_files:
        log_full_question_run(selection.full_run_files)
    console = Console()
    child_invocation = [sys.executable, "-m", "prairielearn_e2e"]
    replay_invocation = ["pl-e2e-test"]
    if command == "diff":
        child_invocation.append("diff")
        replay_invocation.append("diff")
    child_invocation.extend(forwarded)
    runtime = active_runtime()
    replay_arguments = (
        list(forwarded)
        if runtime is None
        else pin_prairielearn_version(forwarded, runtime.identity.commit)
    )
    replay_invocation.extend(replay_arguments)
    if seed is not None:
        console.print(f"E2E fuzz seed: {seed}", markup=False)
    console.print(
        f"Replay without sharding: {shlex.join(replay_invocation)}",
        markup=False,
        soft_wrap=True,
    )
    console.print(f"Running {shard_count} shards in parallel", markup=False)

    with TemporaryDirectory(prefix="pl-e2e-shards-") as temporary, ExitStack() as stack:
        directory = Path(temporary)
        children: list[_Child] = []
        progress = Progress(
            SpinnerColumn(),
            TextColumn("{task.description}"),
            TimeElapsedColumn(),
            console=console,
            disable=not console.is_terminal,
        )
        with progress:
            try:
                tasks = {}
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
                    tasks[index] = progress.add_task(
                        f"Shard {index}/{shard_count}: running", total=None
                    )
                    try:
                        child.process = subprocess.Popen(
                            [
                                *child_invocation,
                                "--shard",
                                f"{index}/{shard_count}",
                                "--shard-report",
                                os.fspath(child.report),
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
                        status = (
                            "passed"
                            if child.returncode == 0
                            else f"failed ({child.returncode})"
                        )
                        label = f"Shard {child.index}/{shard_count}: {status}"
                        progress.update(
                            tasks[child.index], description=label, total=1, completed=1
                        )
                        if not console.is_terminal:
                            console.print(label, markup=False)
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
            status = merge_reports([child.report for child in children], output)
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
    parser = argparse.ArgumentParser(
        prog="pl-e2e-test parallel", description=__doc__, allow_abbrev=False
    )
    parser.add_argument(
        "--shard-count",
        type=int,
        default=6,
        help="number of concurrent shards (default: 6)",
    )
    parser.add_argument(
        "--junitxml", type=Path, help="retain merged JUnit output at this path"
    )
    parser.add_argument("--course-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("command", choices=("run", "diff"))
    parser.add_argument(
        "arguments", nargs=argparse.REMAINDER, help="arguments to forward after --"
    )
    args = parser.parse_args(argv)
    arguments = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
    try:
        return run_parallel(
            arguments,
            command=args.command,
            shard_count=args.shard_count,
            course_root=args.course_root,
            junitxml=args.junitxml,
        )
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
