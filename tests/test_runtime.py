from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from prairielearn_e2e import runtime
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.repository import MaterializedRuntime


def test_remote_latest_resolves_head(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runtime,
        "_remote_refs",
        lambda url, patterns: {"HEAD": "a" * 40},
    )

    assert runtime.resolve_remote_selector("https://example.test/pl.git", "latest") == (
        "a" * 40
    )


@pytest.mark.parametrize(
    ("refs", "expected"),
    [
        ({"refs/heads/release": "b" * 40}, "b" * 40),
        ({"refs/tags/release": "c" * 40}, "c" * 40),
        (
            {
                "refs/tags/release": "d" * 40,
                "refs/tags/release^{}": "e" * 40,
            },
            "e" * 40,
        ),
    ],
)
def test_remote_branch_and_tags_resolve(
    monkeypatch: pytest.MonkeyPatch, refs: dict[str, str], expected: str
) -> None:
    monkeypatch.setattr(runtime, "_remote_refs", lambda url, patterns: refs)

    assert (
        runtime.resolve_remote_selector("https://example.test/pl.git", "release")
        == expected
    )


def test_remote_branch_tag_ambiguity_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        runtime,
        "_remote_refs",
        lambda url, patterns: {
            "refs/heads/release": "a" * 40,
            "refs/tags/release": "b" * 40,
        },
    )

    with pytest.raises(HarnessError, match="both a branch and a tag"):
        runtime.resolve_remote_selector("https://example.test/pl.git", "release")


def test_remote_tag_resolution_only_accepts_an_exact_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        runtime,
        "_remote_refs",
        lambda url, patterns: {
            "refs/heads/3.2.0": "a" * 40,
            "refs/tags/3.2.0": "b" * 40,
            "refs/tags/3.2.0^{}": "c" * 40,
        },
    )

    assert runtime.resolve_remote_tag("https://example.test/pl.git", "3.2.0") == (
        "c" * 40
    )

    monkeypatch.setattr(runtime, "_remote_refs", lambda url, patterns: {})
    with pytest.raises(HarnessError, match="tag 'branch-only' was not found"):
        runtime.resolve_remote_tag("https://example.test/pl.git", "branch-only")


def test_remote_missing_selector_and_network_failure_are_not_cached_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime, "_remote_refs", lambda url, patterns: {})
    with pytest.raises(HarnessError, match="was not found"):
        runtime.resolve_remote_selector("https://example.test/pl.git", "missing")

    def fail(url: str, patterns: tuple[str, ...]) -> dict[str, str]:
        raise HarnessError("network unavailable")

    monkeypatch.setattr(runtime, "_remote_refs", fail)
    with pytest.raises(HarnessError, match="network unavailable"):
        runtime.resolve_remote_selector("https://example.test/pl.git", "latest")


def _git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    ).stdout.strip()


def test_local_selector_uses_local_head_without_fetching(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet", "--initial-branch=main")
    _git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "--allow-empty",
        "--quiet",
        "-m",
        "initial",
    )
    commit = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "branch", "release")
    _git(tmp_path, "tag", "v1")

    assert runtime.resolve_local_selector(tmp_path, "latest") == commit
    assert runtime.resolve_local_selector(tmp_path, "release") == commit
    assert runtime.resolve_local_selector(tmp_path, "v1") == commit
    assert runtime.resolve_local_selector(tmp_path, commit) == commit
    assert runtime.resolve_local_tag(tmp_path, "v1") == commit
    with pytest.raises(HarnessError, match="tag 'release' was not found"):
        runtime.resolve_local_tag(tmp_path, "release")


def test_missing_local_repository_reports_the_path(tmp_path: Path) -> None:
    missing = tmp_path / "PrairieLarn"

    with pytest.raises(
        HarnessError, match=f"working directory does not exist: {missing}"
    ):
        runtime.resolve_local_selector(missing, "latest")


def test_runtime_options_default_latest_and_cli_override(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pl-e2e-test]\nprairielearnVersion = "release"\n'
    )

    configured = runtime.runtime_options([], course_root=tmp_path)
    overridden = runtime.runtime_options(
        ["--prairielearn-version", "f" * 40], course_root=tmp_path
    )

    assert configured.selector == "release"
    assert overridden.selector == "f" * 40


def test_runtime_options_reports_missing_values_without_exiting(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="expected one argument"):
        runtime.runtime_options(["--prairielearn-version"], course_root=tmp_path)


@pytest.mark.parametrize(
    "arguments",
    [
        ["--prairielearn-version", "release", "-q"],
        ["--prairielearn-version=release", "-q"],
        ["-q"],
    ],
)
def test_pin_prairielearn_version_replaces_the_replay_selector(
    arguments: list[str],
) -> None:
    commit = "a" * 40

    assert runtime.pin_prairielearn_version(arguments, commit) == [
        "-q",
        "--prairielearn-version",
        commit,
    ]


def test_bootstrap_uses_frozen_uv_overlay_and_exact_materialized_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    caller_cwd = Path.cwd()
    selected = tmp_path / "PrairieLearn"
    options = runtime.RuntimeOptions(tmp_path, None, "latest", selected)
    identity = runtime.PrairieLearnIdentity(
        "https://example.test/PrairieLearn.git", "latest", "a" * 40
    )
    calls: list[tuple[list[str], dict[str, Any]]] = []

    class FakeRepository:
        def __init__(self, source: object) -> None:
            self.source = source

        def materialize_runtime(
            self, destination: Path | None = None, clone_path: Path | None = None
        ) -> MaterializedRuntime:
            assert clone_path == selected
            assert destination is None
            destination = tmp_path / "runtime"
            python_path = destination / "python"
            elements_path = destination / "elements"
            python_path.mkdir(parents=True)
            elements_path.mkdir()
            (python_path / "pyproject.toml").write_text(
                "[project]\nname='prairielearn'\nversion='0.0.0'\n"
            )
            return MaterializedRuntime(python_path, elements_path)

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 7)

    monkeypatch.setattr(runtime, "runtime_options", lambda *a, **k: options)
    monkeypatch.setattr(runtime, "resolve_identity", lambda selected: identity)
    monkeypatch.setattr(runtime, "PrairieLearnRepository", FakeRepository)
    monkeypatch.setattr(runtime.shutil, "which", lambda command: "/usr/bin/uv")
    monkeypatch.setattr(runtime, "_uv_project_root", lambda root: tmp_path)
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    assert (
        runtime.bootstrap_command(
            ["--question-path", "questions"],
            arguments=["--question-path", "questions"],
            course_root=tmp_path,
        )
        == 7
    )

    command, kwargs = calls[0]
    assert command[:4] == ["/usr/bin/uv", "run", "--project", str(tmp_path)]
    assert "--frozen" in command
    assert "--with" in command
    assert command[-5:] == [
        "python",
        "-m",
        "prairielearn_e2e",
        "--question-path",
        "questions",
    ]
    assert kwargs["env"]["PL_E2E_RUNTIME_COMMIT"] == "a" * 40
    assert kwargs["env"]["PL_E2E_RUNTIME_ROOT"] == str(tmp_path / "runtime")
    assert kwargs["env"]["PL_E2E_RUNTIME_SOURCE_PATH"] == str(selected)
    assert kwargs["cwd"] == caller_cwd


def test_bootstrap_preserves_relative_paths_and_callers_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    caller = tmp_path / "caller"
    course = caller / "courses" / "cs101"
    course.mkdir(parents=True)
    monkeypatch.chdir(caller)
    options = runtime.RuntimeOptions(course, caller / "ci/e2e.toml", "latest", None)
    identity = runtime.PrairieLearnIdentity(
        "https://example.test/PrairieLearn.git", "latest", "a" * 40
    )
    calls: list[tuple[list[str], dict[str, Any]]] = []

    class FakeRepository:
        def __init__(self, source: object) -> None:
            self.source = source

        def materialize_runtime(
            self, destination: Path | None = None, clone_path: Path | None = None
        ) -> MaterializedRuntime:
            assert destination is None
            destination = tmp_path / "runtime"
            python_path = destination / "python"
            elements_path = destination / "elements"
            python_path.mkdir(parents=True)
            elements_path.mkdir()
            (python_path / "pyproject.toml").write_text("[project]\n")
            return MaterializedRuntime(python_path, elements_path)

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(runtime, "runtime_options", lambda *a, **k: options)
    monkeypatch.setattr(runtime, "resolve_identity", lambda selected: identity)
    monkeypatch.setattr(runtime, "PrairieLearnRepository", FakeRepository)
    monkeypatch.setattr(runtime.shutil, "which", lambda command: "/usr/bin/uv")
    monkeypatch.setattr(runtime, "_uv_project_root", lambda root: caller)
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    command = [
        "diff",
        "--course-root",
        "courses/cs101",
        "--config=ci/e2e.toml",
        "--prairielearn-path",
        "PrairieLearn",
        "--shard-report",
        "reports/shard.json",
        "--junitxml=reports/results.xml",
    ]
    assert (
        runtime.bootstrap_command(command, arguments=command, course_root=course) == 0
    )

    launched, kwargs = calls[0]
    forwarded = launched[launched.index("prairielearn_e2e") + 1 :]
    assert forwarded == command
    assert kwargs["cwd"] == caller


def test_bootstrap_checks_the_uv_project_before_resolving_the_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    options = runtime.RuntimeOptions(tmp_path, None, "latest", None)
    monkeypatch.setattr(runtime, "runtime_options", lambda *args, **kwargs: options)
    monkeypatch.setattr(runtime.shutil, "which", lambda command: "/usr/bin/uv")

    def missing_project(root: Path) -> Path:
        raise HarnessError("Could not find the uv project needed to launch the runtime")

    monkeypatch.setattr(runtime, "_uv_project_root", missing_project)
    monkeypatch.setattr(
        runtime,
        "resolve_identity",
        lambda options: pytest.fail("runtime resolution must follow local checks"),
    )

    with pytest.raises(HarnessError, match="Could not find the uv project"):
        runtime.bootstrap_command([], arguments=[], course_root=tmp_path)


@pytest.mark.parametrize(("returncode", "expected"), [(-2, 130), (-15, 143)])
def test_bootstrap_translates_child_signals_to_shell_statuses(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    returncode: int,
    expected: int,
) -> None:
    options = runtime.RuntimeOptions(tmp_path, None, "latest", None)
    identity = runtime.PrairieLearnIdentity(
        "https://example.test/PrairieLearn.git", "latest", "a" * 40
    )

    class FakeRepository:
        def __init__(self, source: object) -> None:
            self.source = source

        def materialize_runtime(
            self, destination: Path | None = None, clone_path: Path | None = None
        ) -> MaterializedRuntime:
            assert destination is None
            destination = tmp_path / "runtime"
            python_path = destination / "python"
            elements_path = destination / "elements"
            python_path.mkdir(parents=True)
            elements_path.mkdir()
            return MaterializedRuntime(python_path, elements_path)

    monkeypatch.setattr(runtime, "runtime_options", lambda *a, **k: options)
    monkeypatch.setattr(runtime, "resolve_identity", lambda selected: identity)
    monkeypatch.setattr(runtime, "PrairieLearnRepository", FakeRepository)
    monkeypatch.setattr(runtime.shutil, "which", lambda command: "/usr/bin/uv")
    monkeypatch.setattr(runtime, "_uv_project_root", lambda root: tmp_path)
    monkeypatch.setattr(
        runtime.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, returncode),
    )

    assert runtime.bootstrap_command([], arguments=[], course_root=tmp_path) == expected


def test_bootstrap_returns_130_on_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    options = runtime.RuntimeOptions(tmp_path, None, "latest", None)
    identity = runtime.PrairieLearnIdentity(
        "https://example.test/PrairieLearn.git", "latest", "a" * 40
    )

    class FakeRepository:
        def __init__(self, source: object) -> None:
            self.source = source

        def materialize_runtime(
            self, destination: Path | None = None, clone_path: Path | None = None
        ) -> MaterializedRuntime:
            assert destination is None
            destination = tmp_path / "runtime"
            python_path = destination / "python"
            elements_path = destination / "elements"
            python_path.mkdir(parents=True)
            elements_path.mkdir()
            return MaterializedRuntime(python_path, elements_path)

    def interrupt(command: list[str], **kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(runtime, "runtime_options", lambda *a, **k: options)
    monkeypatch.setattr(runtime, "resolve_identity", lambda selected: identity)
    monkeypatch.setattr(runtime, "PrairieLearnRepository", FakeRepository)
    monkeypatch.setattr(runtime.shutil, "which", lambda command: "/usr/bin/uv")
    monkeypatch.setattr(runtime, "_uv_project_root", lambda root: tmp_path)
    monkeypatch.setattr(runtime.subprocess, "run", interrupt)

    assert runtime.bootstrap_command([], arguments=[], course_root=tmp_path) == 130


def test_active_runtime_prevents_recursive_bootstrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "pyproject.toml").write_text("[project]\n")
    (tmp_path / "elements").mkdir()
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/pl.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)

    assert runtime.bootstrap_command([], arguments=[], course_root=tmp_path) is None


@pytest.mark.parametrize("selector", ["release", "b" * 40])
def test_active_runtime_rejects_a_different_requested_selector(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, selector: str
) -> None:
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "pyproject.toml").write_text("[project]\n")
    (tmp_path / "elements").mkdir()
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/pl.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)

    with pytest.raises(HarnessError, match="does not match requested selector"):
        runtime.bootstrap_command(
            ["--prairielearn-version", selector],
            arguments=["--prairielearn-version", selector],
            course_root=tmp_path,
        )


def test_active_runtime_accepts_its_exact_commit_selector(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "pyproject.toml").write_text("[project]\n")
    (tmp_path / "elements").mkdir()
    monkeypatch.setenv("PL_E2E_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("PL_E2E_RUNTIME_URL", "https://example.test/pl.git")
    monkeypatch.setenv("PL_E2E_RUNTIME_SELECTOR", "latest")
    monkeypatch.setenv("PL_E2E_RUNTIME_COMMIT", "a" * 40)

    assert (
        runtime.bootstrap_command(
            ["--prairielearn-version", "a" * 40],
            arguments=["--prairielearn-version", "a" * 40],
            course_root=tmp_path,
        )
        is None
    )


def test_active_override_validation_uses_the_bootstrapped_source_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    selected = tmp_path / "PrairieLearn"
    context = runtime.RuntimeContext(
        runtime.PrairieLearnIdentity("https://example.test/pl.git", "latest", "a" * 40),
        tmp_path / "runtime",
        selected,
    )
    options = runtime.RuntimeOptions(tmp_path, None, "a" * 40, selected)
    monkeypatch.setattr(
        runtime,
        "resolve_identity",
        lambda options: pytest.fail("active override validation must not run Git"),
    )

    runtime.validate_active_runtime(context, options)

    with pytest.raises(HarnessError, match="does not match requested selector"):
        runtime.validate_active_runtime(
            context,
            runtime.RuntimeOptions(
                tmp_path, None, "a" * 40, tmp_path / "other-repository"
            ),
        )
