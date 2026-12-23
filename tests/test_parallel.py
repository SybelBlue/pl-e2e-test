from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self, cast

import pytest
from rich.console import Console

from pl_e2e_test import parallel, run_parallel
from pl_e2e_test.errors import HarnessError
from pl_e2e_test.reporting import write_empty_shard_report
from pl_e2e_test.runtime import PrairieLearnIdentity
from pl_e2e_test.sharding import parse_shard
from pl_e2e_test.ui import CliContext

TEST_IDENTITY = PrairieLearnIdentity(
    "https://example.test/PrairieLearn.git", "exact", "a" * 40
)


def test_schema_preflight_covers_pytest_options_and_skips_collection_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert parallel._needs_schema_preflight(
        "run", [], ["--question-path", "questions"], None
    )
    monkeypatch.setenv("PYTEST_ADDOPTS", "--question-path questions")
    assert parallel._needs_schema_preflight("run", [], [], None)
    assert not parallel._needs_schema_preflight("run", [], ["--collect-only"], None)


def test_schema_failure_stops_parallel_run_before_shards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(parallel, "bootstrap_command", lambda *args, **kwargs: None)

    def fail_schema(*args: object) -> None:
        del args
        raise HarnessError("selected schema unavailable")

    monkeypatch.setattr(parallel, "ensure_question_schema", fail_schema)
    monkeypatch.setattr(
        parallel.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("shards should not be started"),
    )

    assert run_parallel(["--question-path", "questions"], course_root=tmp_path) == 4
    error = capsys.readouterr().err
    assert error.count("selected schema unavailable") == 1
    assert "merge shard reports" not in error


@pytest.fixture(autouse=True)
def _runtime_context(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    runtime_root = tmp_path / "pl-runtime"
    (runtime_root / "python").mkdir(parents=True)
    (runtime_root / "python" / "pyproject.toml").write_text(
        "[project]\nname='prairielearn'\nversion='0.0.0'\n"
    )
    (runtime_root / "elements").mkdir()
    schema = runtime_root / "src/schemas/schemas/infoQuestion.json"
    schema.parent.mkdir(parents=True)
    schema.write_text("{}")
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(runtime_root))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/PrairieLearn.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)


@pytest.mark.parametrize(
    ("command", "arguments", "expected"),
    [
        ("run", [], None),
        ("run", ["--fuzz-seeds"], 123),
        ("diff", [], 123),
        ("run", ["--fuzz-seed=42"], 42),
        ("diff", ["--fuzz-seed", "0"], 0),
    ],
)
def test_seed_policy(
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    arguments: list[str],
    expected: int | None,
) -> None:
    monkeypatch.setattr(parallel.secrets, "randbits", lambda _: 123)
    forwarded, seed = parallel._arguments(arguments, command)
    assert seed == expected
    assert forwarded[: len(arguments)] == arguments
    if expected == 123:
        assert forwarded[-2:] == ["--fuzz-seed", "123"]
    else:
        assert forwarded == arguments


@pytest.mark.parametrize(
    "argument",
    [
        "--shard",
        "--shard=1/2",
        "--shard-report=x",
        "--junitxml=x",
        "--junit-xml",
        "--course-root=x",
    ],
)
def test_rejects_owned_options(argument: str) -> None:
    with pytest.raises(ValueError):
        run_parallel([argument])


@pytest.mark.parametrize("count", [0, -1, True])
def test_invalid_count(count: int) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        run_parallel([], shard_count=count)


@pytest.mark.parametrize(
    ("completions", "descriptions", "styles"),
    [
        (
            [(2, True), (1, True)],
            ["1 passed", "2 passed"],
            ["green", "green"],
        ),
        (
            [(3, True), (1, False), (2, True)],
            ["1 passed", "1 passed, 1 failed", "2 passed, 1 failed"],
            ["green", "red", "red"],
        ),
    ],
)
def test_shard_progress_aggregates_and_refreshes_each_completion(
    monkeypatch: pytest.MonkeyPatch,
    completions: list[tuple[int, bool]],
    descriptions: list[str],
    styles: list[str],
) -> None:
    created: list[FakeProgress] = []

    class FakeProgress:
        def __init__(self, *columns: object, **kwargs: object) -> None:
            self.columns = columns
            self.kwargs = kwargs
            self.added: list[tuple[str, dict[str, object]]] = []
            self.updates: list[tuple[dict[str, object], object, object]] = []
            created.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def add_task(self, description: str, **kwargs: object) -> int:
            self.added.append((description, kwargs))
            return 42

        def update(self, task: int, **kwargs: object) -> None:
            assert task == 42
            bar = next(
                column
                for column in self.columns
                if isinstance(column, parallel.BarColumn)
            )
            self.updates.append((kwargs, bar.complete_style, bar.finished_style))

    monkeypatch.setattr(parallel, "Progress", FakeProgress)

    with parallel._shard_progress(
        Console(file=io.StringIO()), len(completions), disable=False
    ) as complete:
        for index, succeeded in completions:
            complete(index, succeeded)

    assert len(created) == 1
    progress = created[0]
    assert progress.added == [("running", {"total": len(completions)})]
    assert [update[0]["completed"] for update in progress.updates] == list(
        range(1, len(completions) + 1)
    )
    assert [update[0]["description"] for update in progress.updates] == descriptions
    assert all(update[0]["refresh"] is True for update in progress.updates)
    assert [update[1] for update in progress.updates] == styles
    assert [update[2] for update in progress.updates] == styles


def test_shard_progress_can_be_disabled() -> None:
    output = io.StringIO()
    console = Console(file=output, force_terminal=True)

    with parallel._shard_progress(console, 2, disable=True) as complete:
        complete(1, True)
        complete(2, False)

    assert output.getvalue() == ""


class FinishedProcess:
    def __init__(self, status: int):
        self.status = status

    def poll(self) -> int:
        return self.status

    def wait(self, timeout: float | None = None) -> int:
        return self.status


@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("failure", ["none", "missing", "corrupt", "launch", "exit"])
def test_orchestration_and_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, terminal: bool, failure: str
) -> None:
    output = io.StringIO()
    context = CliContext(
        console=Console(file=output, force_terminal=terminal, width=120),
        error_console=Console(file=output, force_terminal=terminal, width=120),
    )
    commands: list[list[str]] = []
    reports: list[Path] = []

    def popen(command: list[str], **kwargs: Any) -> FinishedProcess:
        commands.append(command)
        assert kwargs["cwd"] == tmp_path
        assert command[:3] == [sys.executable, "-m", "pl_e2e_test"]
        assert command[3:11] == [
            "--color",
            "never",
            "-qq",
            "run",
            "--question-path",
            "questions with spaces",
            "--fuzz-seeds",
            "--fuzz-seed=42",
        ]
        assert command[-3:] == ["--", "-m", "render"]
        shard = parse_shard(command[command.index("--shard") + 1])
        report = Path(command[command.index("--shard-report") + 1])
        reports.append(report)
        kwargs["stdout"].write(
            "hidden success output" if shard.index != 1 else "failure details"
        )
        kwargs["stdout"].flush()
        kwargs["stderr"].write("a warning\n")
        kwargs["stderr"].flush()
        if shard.index == 1 and failure == "launch":
            raise OSError("cannot start child")
        if shard.index != 1 or failure not in {"missing", "corrupt"}:
            write_empty_shard_report(
                report, shard, fuzz_seed=42, prairielearn=TEST_IDENTITY
            )
        elif failure == "corrupt":
            report.write_text("invalid json")
        return FinishedProcess(7 if failure == "exit" and shard.index == 1 else 0)

    monkeypatch.setattr(parallel.subprocess, "Popen", popen)
    result = run_parallel(
        [
            "--question-path",
            "questions with spaces",
            "--fuzz-seeds",
            "--fuzz-seed=42",
        ],
        pytest_args=["-m", "render"],
        shard_count=3,
        course_root=tmp_path,
        junitxml="combined.xml",
        context=context,
    )
    assert (
        result
        == {"none": 0, "missing": 2, "corrupt": 2, "launch": 2, "exit": 7}[failure]
    )
    assert len(commands) == 3
    assert all(not path.exists() for path in reports)
    assert "a warning" in output.getvalue()
    assert "hidden success output" not in output.getvalue()
    rendered = output.getvalue()
    if not terminal:
        assert "Running 3 shards in parallel" in rendered
    assert ("Shards" in rendered) is terminal
    if terminal:
        assert "3/3" in rendered
        if failure in {"missing", "launch", "exit"}:
            assert "2 passed, 1 failed" in rendered
        else:
            assert "3 passed" in rendered
        assert all(f"Shard {index}/3" not in rendered for index in range(1, 4))
    if failure in {"none", "exit"}:
        assert (tmp_path / "combined.xml").is_file()
    if failure == "launch":
        assert "cannot start child" in output.getvalue()
    if failure == "exit":
        assert "failure details" in output.getvalue()


def test_cli_forwards_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Sequence[str], dict[str, Any]]] = []

    def run(arguments: Sequence[str], **kwargs: Any) -> int:
        calls.append((arguments, kwargs))
        return 3

    monkeypatch.setattr(parallel, "run_parallel", run)
    assert (
        parallel.main(
            [
                "diff",
                "--shard-count",
                "2",
                "--junitxml",
                "out.xml",
                "--base",
                "main",
                "--fuzz-seed",
                "4",
            ]
        )
        == 3
    )
    assert calls == [
        (
            [
                "--base",
                "main",
                "--head",
                "HEAD",
                "--seed-count",
                "10",
                "--fuzz-seed",
                "4",
            ],
            {
                "pytest_args": (),
                "command": "diff",
                "shard_count": 2,
                "course_root": None,
                "junitxml": Path("out.xml"),
                "context": calls[0][1]["context"],
            },
        )
    ]


def test_bootstrap_resolves_junit_path_against_course_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], list[str], Path]] = []

    def bootstrap(
        command: Sequence[str], *, arguments: Sequence[str], course_root: Path
    ) -> int:
        calls.append((list(command), list(arguments), course_root))
        return 7

    monkeypatch.setattr(parallel, "bootstrap_command", bootstrap)

    assert run_parallel([], course_root=tmp_path, junitxml="out.xml") == 7
    assert calls == [
        (
            [
                "--color",
                "auto",
                "parallel",
                "run",
                "--course-root",
                str(tmp_path),
                "--shard-count",
                "6",
                "--junitxml",
                str(tmp_path / "out.xml"),
            ],
            [],
            tmp_path,
        )
    ]


def test_real_processes_overlap_and_cleanup_on_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original_popen = subprocess.Popen
    processes: list[subprocess.Popen[str]] = []
    reports: list[Path] = []
    # Each child must observe both processes alive before it finishes. Serial
    # execution times out and fails, without relying on a timing speedup assertion.
    script = """
import pathlib, sys, time
root = pathlib.Path(sys.argv[1])
(root / sys.argv[2]).touch()
deadline = time.monotonic() + 10
while len(list(root.glob('ready-*'))) != 2:
    if time.monotonic() > deadline:
        raise SystemExit(9)
    time.sleep(.01)
time.sleep(30)
"""

    def popen(command: list[str], **kwargs: Any) -> subprocess.Popen[str]:
        reports.append(Path(command[command.index("--shard-report") + 1]))
        process = original_popen(
            [sys.executable, "-c", script, str(tmp_path), f"ready-{len(processes)}"],
            **kwargs,
        )
        processes.append(process)
        return process

    original_sleep = parallel.time.sleep

    interrupted = False

    def interrupt_when_ready(seconds: float) -> None:
        nonlocal interrupted
        if not interrupted and len(list(tmp_path.glob("ready-*"))) == 2:
            interrupted = True
            assert all(process.poll() is None for process in processes)
            raise KeyboardInterrupt
        original_sleep(seconds)

    monkeypatch.setattr(parallel.subprocess, "Popen", popen)
    monkeypatch.setattr(parallel.time, "sleep", interrupt_when_ready)
    assert run_parallel([], shard_count=2, course_root=tmp_path) == 130
    assert len(processes) == 2
    assert all(process.poll() is not None for process in processes)
    assert all(not path.parent.exists() for path in reports)


def test_real_shards_match_serial_replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    # Skip each phase before backend initialization: this exercises real discovery,
    # seed generation, collection, execution and merging without network access.
    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text(json.dumps({"uuid": "test", "type": "v3"}))
    (question / ".question-e2e.json").write_text(
        json.dumps(
            {
                "skip_methods": {
                    phase: "fixture"
                    for phase in (
                        "generate",
                        "prepare",
                        "references",
                        "render",
                        "grade",
                    )
                }
            }
        )
    )
    arguments = [
        "--question-path",
        "questions",
        "--seed-count",
        "2",
        "--fuzz-seeds",
        "--fuzz-seed",
        "42",
    ]
    assert (
        run_parallel(
            arguments,
            shard_count=3,
            course_root=tmp_path,
            junitxml="parallel.xml",
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "E2E fuzz seed: 42" in output.splitlines()
    replay = next(
        line.removeprefix("Replay without sharding: ")
        for line in output.splitlines()
        if line.startswith("Replay without sharding: ")
    )
    assert shlex.split(replay) == [
        "pl-e2e-test",
        "run",
        *arguments,
        "--prairielearn-version",
        "a" * 40,
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pl_e2e_test",
            "run",
            *arguments,
            "--",
            "--junitxml",
            str(tmp_path / "serial.xml"),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    def cases(path: Path) -> list[str]:
        return sorted(
            case.attrib["name"].split("::")[-1]
            for case in ET.parse(path).iter("testcase")
        )

    assert cases(tmp_path / "parallel.xml") == cases(tmp_path / "serial.xml")
    assert len(cases(tmp_path / "parallel.xml")) == 10


def test_real_no_change_diff(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    for arguments in [
        ["init", "-q"],
        [
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-qm",
            "initial",
        ],
    ]:
        subprocess.run(
            ["git", *arguments],
            cwd=tmp_path,
            check=True,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"},
        )
    monkeypatch.setattr(
        parallel,
        "bootstrap_command",
        lambda *args, **kwargs: pytest.fail(
            "parallel empty diffs must not bootstrap a runtime"
        ),
    )
    assert (
        run_parallel(
            ["--base", "HEAD"],
            command="diff",
            shard_count=2,
            course_root=tmp_path,
            junitxml="diff.xml",
        )
        == 0
    )
    assert list(ET.parse(tmp_path / "diff.xml").iter("testcase")) == []


def test_empty_parallel_diff_resolves_and_pins_runtime_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in (
        "PL_E2E_RUNTIME_ROOT",
        "PL_E2E_RUNTIME_URL",
        "PL_E2E_RUNTIME_SELECTOR",
        "PL_E2E_RUNTIME_COMMIT",
    ):
        monkeypatch.delenv(name)
    monkeypatch.setattr(
        parallel,
        "_diff_selection",
        lambda arguments, root: (parallel.DiffSelection(()), "selection"),
    )
    identities: list[object] = []

    def resolve(options: object) -> PrairieLearnIdentity:
        identities.append(options)
        return TEST_IDENTITY

    commands: list[list[str]] = []

    def popen(command: list[str], **kwargs: Any) -> FinishedProcess:
        commands.append(command)
        assert kwargs["env"][parallel.DIFF_SELECTION_ENV] == "selection"
        report = Path(command[command.index("--shard-report") + 1])
        write_empty_shard_report(
            report,
            parse_shard(command[command.index("--shard") + 1]),
            prairielearn=TEST_IDENTITY,
        )
        return FinishedProcess(0)

    monkeypatch.setattr(parallel, "resolve_identity", resolve)
    monkeypatch.setattr(parallel.subprocess, "Popen", popen)

    assert (
        run_parallel(
            ["--base", "HEAD"],
            command="diff",
            shard_count=2,
            course_root=tmp_path,
        )
        == 0
    )
    assert len(identities) == 1
    assert len(commands) == 2
    assert all(
        command[command.index("--prairielearn-version") + 1] == TEST_IDENTITY.commit
        for command in commands
    )


def test_diff_preflight_uses_git_toplevel_and_shared_references(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = tmp_path / "course"
    subdirectory = repository / "nested"
    subdirectory.mkdir(parents=True)
    calls: list[tuple[str, str, Path]] = []
    monkeypatch.setattr(parallel, "git_repository_root", lambda start: repository)

    def select(base: str, head: str, root: Path) -> parallel.DiffSelection:
        calls.append((base, head, root))
        return parallel.DiffSelection((Path("questions/example"),))

    monkeypatch.setattr(parallel, "select_diff", select)
    monkeypatch.setattr(parallel, "inherited_diff_selection", lambda *args: None)

    selection, environment = parallel._diff_selection(
        ["--base=origin/main", "--head", "feature"], subdirectory
    )
    assert selection.question_paths == (Path("questions/example"),)
    assert '"base":"origin/main"' in environment
    assert calls == [("origin/main", "feature", repository)]


def test_bad_diff_reference_is_a_cli_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    assert (
        parallel.main(
            [
                "diff",
                "--course-root",
                str(tmp_path),
                "--base",
                "missing-ref",
            ]
        )
        == 2
    )
    assert "unable to compare Git revisions" in capsys.readouterr().err


def test_parallel_diff_outside_git_is_a_cli_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert parallel.main(["diff", "--course-root", str(tmp_path)]) == 2
    assert "could not find the course Git repository" in capsys.readouterr().err


def test_default_six_shards_and_merge_failure_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    outputs: list[Path] = []

    def popen(command: list[str], **kwargs: Any) -> FinishedProcess:
        commands.append(command)
        report = Path(command[command.index("--shard-report") + 1])
        write_empty_shard_report(
            report,
            parse_shard(command[command.index("--shard") + 1]),
            prairielearn=TEST_IDENTITY,
        )
        return FinishedProcess(7)

    def merge(inputs: Sequence[Path], output: Path) -> int:
        assert len(commands) == len(inputs) == 6
        assert all(path.is_file() for path in inputs)
        outputs.append(output)
        output.write_text("merged")
        return 1

    monkeypatch.setattr(parallel.subprocess, "Popen", popen)
    monkeypatch.setattr(parallel, "merge_reports", merge)
    assert run_parallel([], course_root=tmp_path) == 1
    assert all(not path.exists() for path in outputs)


def test_force_kills_child_that_ignores_termination() -> None:
    class StubbornProcess:
        terminated = False
        killed = False
        reaped = False

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True

        def wait(self, timeout: float | None = None) -> int:
            if not self.killed:
                raise subprocess.TimeoutExpired("child", timeout or 0)
            self.reaped = True
            return -9

    process = StubbornProcess()
    child = parallel._Child(
        1,
        Path("unused"),
        io.StringIO(),
        io.StringIO(),
        process=cast(subprocess.Popen[str], process),
    )
    parallel._stop([child])
    assert process.terminated and process.killed and process.reaped


@pytest.mark.parametrize("arguments", [["--fuzz-seed"], ["--fuzz-seed=bad"]])
def test_invalid_seed_is_api_value_error(arguments: list[str]) -> None:
    with pytest.raises(ValueError):
        run_parallel(arguments)
