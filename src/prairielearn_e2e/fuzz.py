"""Run lifecycle fuzz tests for questions changed between two Git refs."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from tempfile import TemporaryDirectory

from .discovery import variant_seeds
from .errors import HarnessError
from .reporting import write_empty_shard_report
from .runner import run_tests
from .runtime import (
    active_runtime,
    bootstrap_command,
    pin_prairielearn_version,
    resolve_identity,
    runtime_options,
)
from .sharding import Shard, parse_shard

QUESTIONS_ROOT = Path("questions")
PYPROJECT_CONFIG = Path("pyproject.toml")
DIFF_SELECTION_ENV = "PL_E2E_DIFF_SELECTION"


@dataclass(frozen=True, slots=True)
class DiffSelection:
    question_paths: tuple[Path, ...]
    full_run_files: tuple[Path, ...] = ()


def git_repository_root(start: Path) -> Path:
    """Return the Git repository containing *start*."""

    try:
        result = subprocess.run(
            ["git", "-C", os.fspath(start), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() if exc.stderr else str(exc)
        raise HarnessError(
            f"could not find the course Git repository: {detail}"
        ) from exc
    return Path(result.stdout.strip()).resolve()


def load_e2e_diff_ignore(config_path: Path) -> list[str]:
    """Load Git-style ignore rules from a course's pyproject.toml."""

    try:
        with config_path.open("rb") as config_file:
            config = tomllib.load(config_file)
    except FileNotFoundError:
        return []
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Unable to read {config_path}: invalid TOML: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"Unable to read {config_path}: {exc}") from exc

    tool_config = config.get("tool", {})
    if not isinstance(tool_config, dict):
        raise TypeError(f"Invalid configuration in {config_path}: tool must be a table")
    e2e_config = tool_config.get("pl-e2e-test", {})
    if not isinstance(e2e_config, dict):
        raise TypeError(
            f"Invalid configuration in {config_path}: tool.pl-e2e-test must be a table"
        )
    ignore_rules = e2e_config.get("diffignore", [])
    if not isinstance(ignore_rules, list) or not all(
        isinstance(rule, str) for rule in ignore_rules
    ):
        raise TypeError(
            f"Invalid configuration in {config_path}: "
            "tool.pl-e2e-test.diffignore must be an array of strings"
        )
    return ignore_rules


def e2e_diff_ignored_files(
    changed_files: Sequence[Path], ignore_rules: Sequence[str]
) -> set[Path]:
    """Return changed files matched using Git's native ignore semantics."""

    if not changed_files or not ignore_rules:
        return set()

    with TemporaryDirectory(prefix="e2e-diff-ignore-") as temporary_directory:
        temporary_root = Path(temporary_directory)
        repository = temporary_root / "repository"
        ignore_file = temporary_root / "exclude"
        ignore_file.write_text("\n".join(ignore_rules), encoding="utf-8")

        subprocess.run(
            ["git", "init", "--quiet", os.fspath(repository)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        result = subprocess.run(
            [
                "git",
                "-C",
                os.fspath(repository),
                "-c",
                f"core.excludesFile={ignore_file}",
                "check-ignore",
                "--no-index",
                "--stdin",
                "-z",
            ],
            check=False,
            capture_output=True,
            input=b"\0".join(os.fsencode(path) for path in changed_files) + b"\0",
        )
        if result.returncode not in (0, 1):
            raise subprocess.CalledProcessError(
                result.returncode,
                result.args,
                output=result.stdout,
                stderr=result.stderr,
            )

    return {Path(os.fsdecode(path)) for path in result.stdout.split(b"\0") if path}


def nonignored_files_outside_questions(
    changed_files: Sequence[Path], ignore_rules: Sequence[str]
) -> list[Path]:
    """Return sorted changed files that cause every question to be tested."""

    ignored_files = e2e_diff_ignored_files(changed_files, ignore_rules)
    return sorted(
        (
            path
            for path in changed_files
            if QUESTIONS_ROOT not in path.parents and path not in ignored_files
        ),
        key=lambda path: path.as_posix(),
    )


def log_full_question_run(outside_files: Sequence[Path]) -> None:
    """Log the changed files responsible for testing every question."""

    print("Non-ignored changed files outside questions; testing every question:")
    for path in outside_files:
        print(f"  - {shlex.quote(path.as_posix())}")


def question_paths_from_changed_files(
    changed_files: Sequence[Path],
    repository_root: Path,
    ignore_rules: Sequence[str] = (),
) -> list[Path]:
    """Select changed questions, or all questions after a shared-file change."""

    ignored_files = e2e_diff_ignored_files(changed_files, ignore_rules)
    relevant_files = [path for path in changed_files if path not in ignored_files]
    return _question_paths_from_relevant_files(relevant_files, repository_root)


def _question_paths_from_relevant_files(
    relevant_files: Sequence[Path], repository_root: Path
) -> list[Path]:
    if any(QUESTIONS_ROOT not in path.parents for path in relevant_files):
        return [QUESTIONS_ROOT]

    question_paths: set[Path] = set()
    for changed_file in relevant_files:
        candidate = changed_file.parent
        while candidate != QUESTIONS_ROOT and QUESTIONS_ROOT in candidate.parents:
            if (repository_root / candidate / "info.json").is_file():
                question_paths.add(candidate)
                break
            candidate = candidate.parent

    return sorted(question_paths, key=lambda path: path.as_posix())


def changed_files_between(base: str, head: str, repository_root: Path) -> list[Path]:
    """Return repository-relative files changed between two Git refs."""

    try:
        result = subprocess.run(
            [
                "git",
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                "--diff-filter=ACDMRT",
                base,
                head,
                "--",
            ],
            cwd=repository_root,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = os.fsdecode(exc.stderr).strip() if exc.stderr else str(exc)
        raise HarnessError(
            f"unable to compare Git revisions {base!r} and {head!r}: {detail}"
        ) from exc
    return [Path(os.fsdecode(path)) for path in result.stdout.split(b"\0") if path]


def select_diff(base: str, head: str, repository_root: Path) -> DiffSelection:
    """Compute one reusable question selection for a Git diff."""

    ignored_patterns = load_e2e_diff_ignore(repository_root / PYPROJECT_CONFIG)
    changed_files = changed_files_between(base, head, repository_root)
    ignored_files = e2e_diff_ignored_files(changed_files, ignored_patterns)
    relevant_files = [path for path in changed_files if path not in ignored_files]
    question_paths = _question_paths_from_relevant_files(
        relevant_files, repository_root
    )
    full_run_files = (
        sorted(
            (path for path in relevant_files if QUESTIONS_ROOT not in path.parents),
            key=lambda path: path.as_posix(),
        )
        if question_paths == [QUESTIONS_ROOT]
        else []
    )
    return DiffSelection(tuple(question_paths), tuple(full_run_files))


def serialize_diff_selection(
    selection: DiffSelection, base: str, head: str, repository_root: Path
) -> str:
    """Serialize a resolved selection for bootstrapped and sharded children."""

    return json.dumps(
        {
            "repository_root": os.fspath(repository_root.resolve()),
            "base": base,
            "head": head,
            "question_paths": [path.as_posix() for path in selection.question_paths],
            "full_run_files": [path.as_posix() for path in selection.full_run_files],
        },
        separators=(",", ":"),
        sort_keys=True,
    )


def inherited_diff_selection(
    base: str, head: str, repository_root: Path
) -> DiffSelection | None:
    """Read a matching parent-computed selection from the environment."""

    raw = os.environ.get(DIFF_SELECTION_ENV)
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise TypeError("selection must be an object")
        if (
            payload.get("repository_root") != os.fspath(repository_root.resolve())
            or payload.get("base") != base
            or payload.get("head") != head
        ):
            return None
        raw_question_paths = payload.get("question_paths")
        raw_full_run_files = payload.get("full_run_files")
        if not isinstance(raw_question_paths, list) or not all(
            isinstance(path, str) for path in raw_question_paths
        ):
            raise TypeError("question_paths must be an array of strings")
        if not isinstance(raw_full_run_files, list) or not all(
            isinstance(path, str) for path in raw_full_run_files
        ):
            raise TypeError("full_run_files must be an array of strings")
    except (json.JSONDecodeError, TypeError) as exc:
        raise HarnessError(f"Invalid inherited diff selection: {exc}") from exc

    question_paths = tuple(Path(path) for path in raw_question_paths)
    full_run_files = tuple(Path(path) for path in raw_full_run_files)
    if any(
        path.is_absolute()
        or ".." in path.parts
        or (path != QUESTIONS_ROOT and QUESTIONS_ROOT not in path.parents)
        for path in question_paths
    ):
        raise HarnessError("Invalid inherited diff selection: invalid question path")
    if any(
        path.is_absolute()
        or ".." in path.parts
        or QUESTIONS_ROOT in path.parents
        or path == QUESTIONS_ROOT
        for path in full_run_files
    ):
        raise HarnessError("Invalid inherited diff selection: invalid full-run path")
    return DiffSelection(question_paths, full_run_files)


def positive_integer(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    if parsed > 2**32:
        raise argparse.ArgumentTypeError("must not exceed 2**32")
    return parsed


def add_diff_reference_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the Git-reference options shared by diff entry points."""

    parser.add_argument("--base", default="main", help="base Git ref (default: main)")
    parser.add_argument("--head", default="HEAD", help="head Git ref (default: HEAD)")


def parse_diff_references(arguments: Sequence[str]) -> tuple[str, str]:
    """Parse diff Git references with the same rules as :func:`main`."""

    parser = argparse.ArgumentParser(
        add_help=False, allow_abbrev=False, exit_on_error=False
    )
    add_diff_reference_arguments(parser)
    try:
        args, _ = parser.parse_known_args(arguments)
    except argparse.ArgumentError as exc:
        raise ValueError(str(exc)) from exc
    return args.base, args.head


def main(argv: Sequence[str] | None = None) -> int:
    raw_arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="pl-e2e-test diff", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--course-root", type=Path)
    parser.add_argument(
        "--config", type=Path, help="TOML config (default: COURSE_ROOT/pyproject.toml)"
    )
    add_diff_reference_arguments(parser)
    parser.add_argument("--seed-count", type=positive_integer, default=10)
    parser.add_argument(
        "--fuzz-seed",
        type=int,
        help="master seed for reproducible pseudo-random variant seeds",
    )
    parser.add_argument(
        "--prairielearn-path",
        type=Path,
        help=(
            "PrairieLearn Git repository containing the installed pinned revision "
            "(default: managed user cache)"
        ),
    )
    parser.add_argument(
        "--prairielearn-version",
        help=(
            "PrairieLearn selector: latest, a full commit, or an unambiguous "
            "branch/tag (default: tool.pl-e2e-test.prairielearnVersion or latest)"
        ),
    )
    parser.add_argument(
        "--e2ediffignore",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--shard",
        type=parse_shard,
        metavar="INDEX/COUNT",
        help="run one one-based shard of the selected question variants",
    )
    parser.add_argument(
        "--shard-report",
        type=Path,
        metavar="PATH",
        help="write a mergeable JSON result blob for this shard",
    )
    args, pytest_args = parser.parse_known_args(raw_arguments)
    if args.e2ediffignore is not None:
        parser.error(
            "--e2ediffignore has been removed; configure "
            "tool.pl-e2e-test.diffignore in COURSE_ROOT/pyproject.toml"
        )
    shard: Shard | None = args.shard
    if args.shard_report is not None and shard is None:
        parser.error("--shard-report requires --shard")
    if shard is not None and args.fuzz_seed is None:
        parser.error("sharded fuzz runs require an explicit shared --fuzz-seed")

    try:
        repository_root = (
            args.course_root.resolve()
            if args.course_root is not None
            else git_repository_root(Path.cwd())
        )
    except (HarnessError, OSError) as exc:
        parser.error(str(exc))

    try:
        selection = inherited_diff_selection(args.base, args.head, repository_root)
        if selection is None:
            selection = select_diff(args.base, args.head, repository_root)
        selection_environment = serialize_diff_selection(
            selection, args.base, args.head, repository_root
        )
    except (HarnessError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    question_paths = list(selection.question_paths)
    if not question_paths:
        print("No non-ignored changed questions; skipping end-to-end fuzz tests.")
        if args.shard_report is not None:
            assert shard is not None
            try:
                runtime = active_runtime()
                identity = (
                    runtime.identity
                    if runtime is not None
                    else resolve_identity(
                        runtime_options(raw_arguments, course_root=repository_root)
                    )
                )
                write_empty_shard_report(
                    args.shard_report,
                    shard,
                    fuzz_seed=args.fuzz_seed,
                    prairielearn=identity,
                )
            except (
                HarnessError,
                PackageNotFoundError,
                OSError,
                TypeError,
                ValueError,
            ) as exc:
                parser.error(f"unable to identify PrairieLearn for shard report: {exc}")
        return 0
    try:
        bootstrap_status = bootstrap_command(
            ["diff", *raw_arguments],
            arguments=raw_arguments,
            course_root=repository_root,
            extra_environment={DIFF_SELECTION_ENV: selection_environment},
        )
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    if bootstrap_status is not None:
        return bootstrap_status
    if selection.full_run_files and args.shard_report is None:
        log_full_question_run(selection.full_run_files)

    fuzz_seed = args.fuzz_seed
    if fuzz_seed is None:
        fuzz_seed = secrets.randbits(64)
    seeds = variant_seeds({}, args.seed_count, fuzz_seed)
    print(f"E2E fuzz seed: {fuzz_seed}")
    print(f"Variant seeds: {', '.join(str(seed) for seed in seeds)}")
    replay_arguments = ["pl-e2e-test", "diff", "--fuzz-seed", str(fuzz_seed)]
    test_arguments: list[str] = []
    if args.config is not None:
        replay_arguments.extend(("--config", os.fspath(args.config)))
        test_arguments.extend(("--config", os.fspath(args.config)))
    if args.prairielearn_path is not None:
        replay_arguments.extend(
            ("--prairielearn-path", os.fspath(args.prairielearn_path))
        )
        test_arguments.extend(
            ("--prairielearn-path", os.fspath(args.prairielearn_path))
        )
    runtime = active_runtime()
    assert runtime is not None
    replay_arguments = pin_prairielearn_version(
        replay_arguments, runtime.identity.commit
    )
    test_arguments = pin_prairielearn_version(test_arguments, runtime.identity.commit)
    if shard is not None:
        replay_arguments.extend(("--shard", str(shard)))
        test_arguments.extend(("--shard", str(shard)))
    if args.shard_report is not None:
        test_arguments.extend(("--shard-report", os.fspath(args.shard_report)))
    print(f"Replay with: {shlex.join(replay_arguments)}", flush=True)

    test_arguments.extend(
        [
            "--seed-count",
            str(args.seed_count),
            "--fuzz-seed",
            str(fuzz_seed),
        ]
    )
    for question_path in question_paths:
        print(
            f"Testing {shlex.quote(os.fspath(question_path))} "
            f"with {args.seed_count} fuzz seeds.",
            flush=True,
        )
        test_arguments.extend(("--question-path", os.fspath(question_path)))
    test_arguments.extend(pytest_args)
    return run_tests(test_arguments, course_root=repository_root)
