"""Cyclopts command tree for the :command:`pl-e2e-test` console script."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as distribution_version
from pathlib import Path
from typing import Annotated, Literal, cast

from cyclopts import App, Parameter
from cyclopts.exceptions import CycloptsError
from rich.text import Text

from .errors import HarnessError
from .ui import CliContext, ColorChoice, UvHelpFormatter, make_console, split_error_tip

_HIDDEN_TOKENS = Parameter(show=False, allow_leading_hyphen=True)
_CONTEXT = Parameter(parse=False)
_QUIET = Parameter(name=("--quiet", "-q"), count=True)
_VERBOSE = Parameter(name=("--verbose", "-v"), count=True)
_REPEAT_PATH = Parameter(negative_iterable=())
_FLAG = Parameter(negative=False)


class CliUsageError(ValueError):
    """A command was syntactically valid but violates the CLI contract."""

    def __init__(self, message: str, *, tip: str | None = None) -> None:
        super().__init__(message)
        self.tip = tip


def _installed_version() -> str:
    return f"pl-e2e-test {distribution_version('pl-e2e-test')}"


app = App(
    name="pl-e2e-test",
    help="Fuzz PrairieLearn question lifecycles against the real Python element runtime.",
    version=_installed_version,
    version_flags=("--version", "-V"),
    help_formatter=UvHelpFormatter(),
    exit_on_error=False,
    print_error=False,
    result_action="return_value",
)

parallel_app = App(
    name="parallel",
    help=(
        "Run local shards concurrently with `parallel run` or `parallel diff` "
        "and merge their results."
    ),
    help_formatter=UvHelpFormatter(),
    exit_on_error=False,
    print_error=False,
    result_action="return_value",
)
cache_app = App(
    name="cache",
    help="Manage cached PrairieLearn runtimes with `cache clean`.",
    help_formatter=UvHelpFormatter(),
    exit_on_error=False,
    print_error=False,
    result_action="return_value",
)
app.command(parallel_app)
app.command(cache_app)


def _runtime_arguments(
    *,
    course_root: Path | None,
    config: Path | None,
    prairielearn_path: Path | None,
    prairielearn_version: str | None,
) -> list[str]:
    arguments: list[str] = []
    if course_root is not None:
        arguments.extend(("--course-root", os.fspath(course_root)))
    if config is not None:
        arguments.extend(("--config", os.fspath(config)))
    if prairielearn_path is not None:
        arguments.extend(("--prairielearn-path", os.fspath(prairielearn_path)))
    if prairielearn_version is not None:
        arguments.extend(("--prairielearn-version", prairielearn_version))
    return arguments


def _run_arguments(
    *,
    question_path: tuple[Path, ...],
    seed_count: int,
    fuzz_seed: int | None,
    fuzz_seeds: bool,
    shard: str | None,
    shard_report: Path | None,
    seed_replay_command: str,
) -> list[str]:
    if seed_count < 1:
        raise CliUsageError("--seed-count must be at least 1")
    arguments = ["--seed-count", str(seed_count)]
    for path in question_path:
        arguments.extend(("--question-path", os.fspath(path)))
    if fuzz_seed is not None:
        arguments.extend(("--fuzz-seed", str(fuzz_seed)))
    if fuzz_seeds:
        arguments.append("--fuzz-seeds")
    if shard is not None:
        arguments.extend(("--shard", shard))
    if shard_report is not None:
        arguments.extend(("--shard-report", os.fspath(shard_report)))
    if seed_replay_command != "pl-e2e-test run":
        arguments.extend(("--seed-replay-command", seed_replay_command))
    return arguments


@app.command
def run(
    *pytest_args: Annotated[str, _HIDDEN_TOKENS],
    question_path: Annotated[tuple[Path, ...], _REPEAT_PATH] = (),
    seed_count: int = 3,
    fuzz_seed: int | None = None,
    fuzz_seeds: Annotated[bool, _FLAG] = False,
    course_root: Path | None = None,
    config: Path | None = None,
    prairielearn_path: Path | None = None,
    prairielearn_version: str | None = None,
    shard: str | None = None,
    shard_report: Path | None = None,
    seed_replay_command: Annotated[str, Parameter(show=False)] = "pl-e2e-test run",
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Run the installed PrairieLearn lifecycle tests.

    Parameters
    ----------
    question_path
        info.json, question directory, or parent directory; repeatable.
    seed_count
        Number of variant seeds to test.
    fuzz_seed
        Master seed for reproducible pseudo-random variant seeds.
    fuzz_seeds
        Generate a master seed when --fuzz-seed is not supplied.
    course_root
        PrairieLearn course root; defaults to the working directory.
    config
        TOML config; defaults to COURSE_ROOT/pyproject.toml.
    prairielearn_path
        Authoritative local PrairieLearn Git repository.
    prairielearn_version
        PrairieLearn selector overriding the course configuration.
    shard
        One-based INDEX/COUNT shard to run.
    shard_report
        Write a mergeable report for --shard.
    """

    arguments = _runtime_arguments(
        course_root=course_root,
        config=config,
        prairielearn_path=prairielearn_path,
        prairielearn_version=prairielearn_version,
    )
    arguments.extend(
        _run_arguments(
            question_path=question_path,
            seed_count=seed_count,
            fuzz_seed=fuzz_seed,
            fuzz_seeds=fuzz_seeds,
            shard=shard,
            shard_report=shard_report,
            seed_replay_command=seed_replay_command,
        )
    )
    from .runner import run_tests

    return run_tests(
        arguments, pytest_args=pytest_args, course_root=course_root, context=_ctx
    )


@app.command
def watch(
    *,
    question_path: Annotated[tuple[Path, ...], _REPEAT_PATH] = (),
    watch: Annotated[tuple[str, ...], _REPEAT_PATH] = (),
    seed_count: int = 10,
    fuzz_seed: int | None = None,
    jobs: int = 4,
    ignore_whitespace: bool = True,
    exit_on_drift: Annotated[bool, _FLAG] = False,
    course_root: Path | None = None,
    config: Path | None = None,
    prairielearn_path: Path | None = None,
    prairielearn_version: str | None = None,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Compare fixed question seeds against a live, session-scoped baseline.

    Repeat --watch with repository-relative globs to select triggering files.
    A shared-file change reruns every selected question.
    """

    if seed_count < 1 or seed_count > 2**32:
        raise CliUsageError("--seed-count must be between 1 and 4294967296")
    if jobs < 1:
        raise CliUsageError("--jobs must be at least 1")
    from .runtime import bootstrap_command

    root = (course_root or Path.cwd()).resolve()
    runtime_arguments = _runtime_arguments(
        course_root=root,
        config=config,
        prairielearn_path=prairielearn_path,
        prairielearn_version=prairielearn_version,
    )
    invocation = [
        *runtime_arguments,
        "--seed-count",
        str(seed_count),
        "--jobs",
        str(jobs),
    ]
    for path in question_path:
        invocation.extend(("--question-path", os.fspath(path)))
    for pattern in watch:
        invocation.extend(("--watch", pattern))
    if fuzz_seed is not None:
        invocation.extend(("--fuzz-seed", str(fuzz_seed)))
    if not ignore_whitespace:
        invocation.append("--no-ignore-whitespace")
    if exit_on_drift:
        invocation.append("--exit-on-drift")
    try:
        status = bootstrap_command(
            [*_ctx.global_arguments(), "watch", *invocation],
            arguments=runtime_arguments,
            course_root=root,
        )
        if status is not None:
            return status
        from .watch import run_watch

        return run_watch(
            course_root=root,
            question_paths=question_path,
            seed_count=seed_count,
            fuzz_seed=fuzz_seed,
            jobs=jobs,
            watch_patterns=watch,
            ignore_whitespace=ignore_whitespace,
            exit_on_drift=exit_on_drift,
            config=config,
            context=_ctx,
        )
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        raise CliUsageError(str(exc)) from exc


def _diff_arguments(
    *,
    base: str,
    head: str,
    seed_count: int,
    fuzz_seed: int | None,
    shard: str | None,
    shard_report: Path | None,
) -> list[str]:
    if seed_count < 1 or seed_count > 2**32:
        raise CliUsageError("--seed-count must be between 1 and 4294967296")
    arguments = ["--base", base, "--head", head, "--seed-count", str(seed_count)]
    if fuzz_seed is not None:
        arguments.extend(("--fuzz-seed", str(fuzz_seed)))
    if shard is not None:
        arguments.extend(("--shard", shard))
    if shard_report is not None:
        arguments.extend(("--shard-report", os.fspath(shard_report)))
    return arguments


@app.command
def diff(
    *pytest_args: Annotated[str, _HIDDEN_TOKENS],
    base: str = "main",
    head: str = "HEAD",
    seed_count: int = 10,
    fuzz_seed: int | None = None,
    course_root: Path | None = None,
    config: Path | None = None,
    prairielearn_path: Path | None = None,
    prairielearn_version: str | None = None,
    shard: str | None = None,
    shard_report: Path | None = None,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Fuzz questions selected from a Git diff."""

    from .fuzz import run_diff
    from .sharding import parse_shard

    try:
        parsed_shard = parse_shard(shard) if shard is not None else None
        return run_diff(
            pytest_args,
            base=base,
            head=head,
            seed_count=seed_count,
            fuzz_seed=fuzz_seed,
            course_root=course_root,
            config=config,
            prairielearn_path=prairielearn_path,
            prairielearn_version=prairielearn_version,
            shard=parsed_shard,
            shard_report=shard_report,
            context=_ctx,
        )
    except PackageNotFoundError as exc:
        raise CliUsageError(
            f"unable to identify PrairieLearn for shard report: {exc}"
        ) from exc
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        raise CliUsageError(str(exc)) from exc


def _parallel(
    command: Literal["run", "diff"],
    arguments: Sequence[str],
    *,
    pytest_args: Sequence[str],
    shard_count: int,
    course_root: Path | None,
    junitxml: Path | None,
    context: CliContext,
) -> int:
    from .parallel import run_parallel

    try:
        return run_parallel(
            arguments,
            pytest_args=pytest_args,
            command=command,
            shard_count=shard_count,
            course_root=course_root,
            junitxml=junitxml,
            context=context,
        )
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        raise CliUsageError(str(exc)) from exc


@parallel_app.command(name="run")
def parallel_run(
    *pytest_args: Annotated[str, _HIDDEN_TOKENS],
    shard_count: int = 6,
    junitxml: Path | None = None,
    question_path: Annotated[tuple[Path, ...], _REPEAT_PATH] = (),
    seed_count: int = 3,
    fuzz_seed: int | None = None,
    fuzz_seeds: Annotated[bool, _FLAG] = False,
    course_root: Path | None = None,
    config: Path | None = None,
    prairielearn_path: Path | None = None,
    prairielearn_version: str | None = None,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Run normal lifecycle tests in local shards."""

    arguments = _runtime_arguments(
        course_root=None,
        config=config,
        prairielearn_path=prairielearn_path,
        prairielearn_version=prairielearn_version,
    )
    arguments.extend(
        _run_arguments(
            question_path=question_path,
            seed_count=seed_count,
            fuzz_seed=fuzz_seed,
            fuzz_seeds=fuzz_seeds,
            shard=None,
            shard_report=None,
            seed_replay_command="pl-e2e-test run",
        )
    )
    return _parallel(
        "run",
        arguments,
        pytest_args=pytest_args,
        shard_count=shard_count,
        course_root=course_root,
        junitxml=junitxml,
        context=_ctx,
    )


@parallel_app.command(name="diff")
def parallel_diff(
    *pytest_args: Annotated[str, _HIDDEN_TOKENS],
    shard_count: int = 6,
    junitxml: Path | None = None,
    base: str = "main",
    head: str = "HEAD",
    seed_count: int = 10,
    fuzz_seed: int | None = None,
    course_root: Path | None = None,
    config: Path | None = None,
    prairielearn_path: Path | None = None,
    prairielearn_version: str | None = None,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Run diff-selected lifecycle tests in local shards."""

    arguments = _runtime_arguments(
        course_root=None,
        config=config,
        prairielearn_path=prairielearn_path,
        prairielearn_version=prairielearn_version,
    )
    arguments.extend(
        _diff_arguments(
            base=base,
            head=head,
            seed_count=seed_count,
            fuzz_seed=fuzz_seed,
            shard=None,
            shard_report=None,
        )
    )
    return _parallel(
        "diff",
        arguments,
        pytest_args=pytest_args,
        shard_count=shard_count,
        course_root=course_root,
        junitxml=junitxml,
        context=_ctx,
    )


@app.command(name="add-seed")
def add_seed(
    question_path: Path,
    variant_seed: str,
    *,
    course_root: Path | None = None,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Record a concrete variant seed in a question's regression corpus."""

    from .regression import record_regression_seed

    try:
        changed, seed, config_path = record_regression_seed(
            question_path, variant_seed, course_root=course_root
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise CliUsageError(str(exc)) from exc
    if changed:
        _ctx.out.print(
            f"Added regression seed {seed} to {config_path}",
            markup=False,
            soft_wrap=True,
        )
    else:
        _ctx.out.print(
            f"Regression seed {seed} is already recorded in {config_path}",
            markup=False,
            soft_wrap=True,
        )
    return 0


@app.command
def reports(
    report_paths: tuple[Path, ...],
    *,
    junitxml: Path = Path("pl-e2e-results.xml"),
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Merge shard reports into one terminal and JUnit report."""

    if not report_paths:
        raise CliUsageError("reports requires at least one report path")
    from .reporting import ReportError, merge_reports

    try:
        return merge_reports(report_paths, junitxml, context=_ctx)
    except (OSError, ReportError) as exc:
        raise CliUsageError(str(exc)) from exc


@app.command
def instances(
    *,
    course_root: Path | None = None,
    config: Path | None = None,
    prairielearn_path: Path | None = None,
    prairielearn_version: str | None = None,
    refresh: Annotated[bool, _FLAG] = False,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Show configured, installed, and cached PrairieLearn revisions."""

    from .instances import show_instances

    try:
        show_instances(
            course_root=course_root or Path.cwd(),
            config_path=config,
            prairielearn_path=prairielearn_path,
            prairielearn_version=prairielearn_version,
            refresh=refresh,
            console=_ctx.out,
        )
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        raise CliUsageError(str(exc)) from exc
    return 0


@app.command
def version(
    revision: str | None = None,
    *,
    course_root: Path | None = None,
    config: Path | None = None,
    prairielearn_path: Path | None = None,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Read or update the configured PrairieLearn revision."""

    from .config import load_config

    root = (course_root or Path.cwd()).resolve()
    if revision is None:
        try:
            configured = load_config(config, course_root=root).prairielearn_version
        except (HarnessError, OSError, TypeError, ValueError) as exc:
            raise CliUsageError(str(exc)) from exc
        _ctx.out.print(f"prairielearn {configured}", markup=False)
        return 0

    from .instances import _set_configured_version

    try:
        path, selector, commit = _set_configured_version(
            revision,
            course_root=root,
            config_path=config,
            prairielearn_path=prairielearn_path,
        )
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        raise CliUsageError(str(exc)) from exc
    _ctx.out.print(
        f"Set tool.pl-e2e-test.prairielearnVersion to {selector!r} in {path} "
        f"(commit {commit})",
        markup=False,
        soft_wrap=True,
    )
    return 0


@cache_app.command
def clean(*, _ctx: Annotated[CliContext, _CONTEXT]) -> int:
    """Remove all managed PrairieLearn repositories and runtimes."""

    from .repository import clear_managed_cache

    try:
        cache_root = clear_managed_cache()
    except (HarnessError, OSError) as exc:
        raise CliUsageError(str(exc)) from exc
    _ctx.out.print(
        f"Cleared PrairieLearn instance cache at {cache_root}",
        markup=False,
        soft_wrap=True,
    )
    return 0


@app.command
def help(
    *command: str,
    _ctx: Annotated[CliContext, _CONTEXT],
) -> int:
    """Display documentation for a command."""

    app.help_print(command or None, console=_ctx.out)
    return 0


_PYTEST_PRESENTATION_OPTIONS = {
    "-q",
    "--quiet",
    "-v",
    "--verbose",
    "--tb",
    "-r",
    "--report-chars",
    "--color",
    "-s",
    "--capture",
    "--show-capture",
    "--disable-warnings",
    "--no-header",
    "--no-summary",
}
_PYTEST_COMBINABLE_SHORT_FLAGS = {"q", "v", "s", "x", "l"}
_PYTEST_PRESENTATION_SHORT_FLAGS = {"q", "v", "r", "s"}


def _presentation_option(arguments: Sequence[str]) -> str | None:
    for argument in arguments:
        option = argument.split("=", 1)[0]
        if option in _PYTEST_PRESENTATION_OPTIONS:
            return option
        if argument.startswith("-") and not argument.startswith("--"):
            for flag in argument[1:]:
                if flag in _PYTEST_PRESENTATION_SHORT_FLAGS:
                    return f"-{flag}"
                if flag not in _PYTEST_COMBINABLE_SHORT_FLAGS:
                    break
    return None


@app.meta.default
def _launch(
    *tokens: Annotated[str, _HIDDEN_TOKENS],
    quiet: Annotated[int, _QUIET] = 0,
    verbose: Annotated[int, _VERBOSE] = 0,
    color: Literal["auto", "always", "never"] = "auto",
) -> int:
    """Launch a pl-e2e-test command.

    Parameters
    ----------
    quiet
        Reduce output; repeat for failures-only output.
    verbose
        Add per-variant detail; repeat for per-check detail.
    color
        Control colored terminal output: auto, always, or never.
    """
    if quiet and verbose:
        raise CliUsageError("--quiet and --verbose cannot be used together")
    context = CliContext(
        color=color,
        quiet=min(quiet, 2),
        verbose=min(verbose, 2),
        console=app.console,
        error_console=app.error_console,
    )
    command, bound, ignored = app.parse_args(
        tokens,
        console=context.out,
        error_console=context.err,
        exit_on_error=False,
        print_error=False,
    )
    pytest_args = tuple(bound.arguments.get("pytest_args", ()))
    if pytest_args and "--" not in tokens:
        if "--e2ediffignore" in pytest_args:
            raise CliUsageError(
                "--e2ediffignore has been removed",
                tip="Configure ignore patterns with tool.pl-e2e-test.diffignore.",
            )
        command_name = getattr(command, "__name__", "run").replace("_", " ")
        raise CliUsageError(
            "pytest arguments must follow `--`",
            tip=(f"Use `pl-e2e-test {command_name} [OPTIONS] -- [PYTEST OPTIONS]`."),
        )
    presentation = _presentation_option(pytest_args)
    if presentation is not None and not any(
        argument in {"--help", "--version"} for argument in pytest_args
    ):
        raise CliUsageError(
            f"pytest presentation option {presentation!r} is not supported",
            tip=(
                "Use pl-e2e-test's global --quiet, --verbose, and --color "
                "options before `--`."
            ),
        )
    additional: dict[str, object] = {}
    if "_ctx" in ignored:
        additional["_ctx"] = context
    result = command(*bound.args, **bound.kwargs, **additional)
    return int(result or 0)


def _requested_color(arguments: Sequence[str]) -> ColorChoice:
    before_delimiter = list(arguments)
    if "--" in before_delimiter:
        before_delimiter = before_delimiter[: before_delimiter.index("--")]
    for index, argument in enumerate(before_delimiter):
        if argument.startswith("--color="):
            value = argument.split("=", 1)[1]
        elif argument == "--color" and index + 1 < len(before_delimiter):
            value = before_delimiter[index + 1]
        else:
            continue
        if value in {"auto", "always", "never"}:
            return cast(ColorChoice, value)
    return "auto"


def _normalize_global_options(arguments: Sequence[str]) -> list[str]:
    """Move global flags before the command while preserving the pytest boundary."""

    values = list(arguments)
    delimiter = values.index("--") if "--" in values else len(values)
    native, pytest_tail = values[:delimiter], values[delimiter:]
    globals_: list[str] = []
    command: list[str] = []
    index = 0
    while index < len(native):
        token = native[index]
        if (
            token in {"--quiet", "--verbose"}
            or (len(token) > 1 and token[0] == "-" and set(token[1:]) in ({"q"}, {"v"}))
            or token.startswith("--color=")
        ):
            globals_.append(token)
        elif token == "--color" and index + 1 < len(native):
            globals_.extend((token, native[index + 1]))
            index += 1
        else:
            command.append(token)
        index += 1
    return [*globals_, *command, *pytest_tail]


def _print_cli_error(
    exc: CycloptsError | CliUsageError, context: CliContext, arguments: Sequence[str]
) -> None:
    if isinstance(exc, CliUsageError):
        message, tip = str(exc), exc.tip
        chain: Sequence[str] = ()
    else:
        message, tip = split_error_tip(str(exc))
        chain = exc.command_chain or ()
    first_option = arguments[0].split("=", 1)[0] if arguments else ""
    global_option = first_option in {
        "-h",
        "--help",
        "-V",
        "--version",
        "-q",
        "--quiet",
        "-v",
        "--verbose",
        "--color",
    } or (first_option.startswith("-") and set(first_option[1:]) in ({"q"}, {"v"}))
    if not tip and first_option.startswith("-") and not global_option:
        tip = "Test runs now require `pl-e2e-test run`; pass pytest options after `--`."
    context.error(message, tip=tip)
    context.err.print()
    usage = "pl-e2e-test"
    if chain:
        usage += " " + " ".join(chain)
    context.err.print(Text.assemble(("Usage: ", "bold"), usage, " [OPTIONS]"))
    context.err.print()
    context.err.print("For more information, try '--help'.")


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _normalize_global_options(sys.argv[1:] if argv is None else argv)
    color = _requested_color(arguments)
    output = make_console(color=color)
    errors = make_console(color=color, stderr=True)
    app.console = output
    app.error_console = errors
    app.meta.console = output
    app.meta.error_console = errors
    context = CliContext(color=color, console=output, error_console=errors)
    try:
        result = app.meta(
            arguments,
            console=output,
            error_console=errors,
            exit_on_error=False,
            print_error=False,
            result_action="return_value",
        )
    except (CycloptsError, CliUsageError) as exc:
        _print_cli_error(exc, context, arguments)
        return 2
    except KeyboardInterrupt:
        errors.print("Interrupted.", style="bold red")
        return 130
    return int(result or 0)


if __name__ == "__main__":
    raise SystemExit(main())
