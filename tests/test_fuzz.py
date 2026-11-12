from __future__ import annotations

import json
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest

from prairielearn_e2e import fuzz
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.runtime import (
    PrairieLearnIdentity,
    RuntimeContext,
    RuntimeOptions,
)


@pytest.fixture(autouse=True)
def _skip_runtime_bootstrap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bootstrapped = False
    context = RuntimeContext(
        PrairieLearnIdentity(
            "https://example.test/PrairieLearn.git", "latest", "a" * 40
        ),
        tmp_path / "runtime",
        None,
    )

    def bootstrap(*args: object, **kwargs: object) -> None:
        nonlocal bootstrapped
        bootstrapped = True

    monkeypatch.setattr(fuzz, "bootstrap_command", bootstrap)
    monkeypatch.setattr(
        fuzz, "active_runtime", lambda: context if bootstrapped else None
    )


def test_seed_count_validation() -> None:
    assert fuzz.positive_integer("1") == 1
    with pytest.raises(ValueError, match="at least 1"):
        fuzz.positive_integer("0")
    with pytest.raises(ValueError, match="must not exceed"):
        fuzz.positive_integer(str(2**32 + 1))


def test_runtime_option_abbreviations_are_not_consumed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        fuzz,
        "changed_files_between",
        lambda base, head, repository_root: [Path("questions/example/server.py")],
    )
    calls: list[list[str]] = []
    monkeypatch.setattr(
        fuzz,
        "run_tests",
        lambda arguments, **kwargs: calls.append(arguments) or 0,
    )

    assert (
        fuzz.main(
            [
                "--course-root",
                str(tmp_path),
                "--prairielearn-v",
                "release",
            ]
        )
        == 2
    )
    assert calls == []


def test_finds_changed_question_directories(tmp_path: Path) -> None:
    first = tmp_path / "questions" / "chapter" / "first"
    first.mkdir(parents=True)
    (first / "info.json").write_text("{}", encoding="utf-8")
    spaced = tmp_path / "questions" / "chapter" / "with space "
    spaced.mkdir()
    (spaced / "info.json").write_text("{}", encoding="utf-8")

    question_paths = fuzz.question_paths_from_changed_files(
        [
            Path("questions/chapter/first/server.py"),
            Path("questions/chapter/first/assets/image.svg"),
            Path("questions/chapter/removed/question.html"),
            Path("questions/chapter/with space /question.html"),
        ],
        tmp_path,
    )

    assert question_paths == [
        Path("questions/chapter/first"),
        Path("questions/chapter/with space "),
    ]


def test_ignored_files_do_not_expand_question_selection(tmp_path: Path) -> None:
    question = tmp_path / "questions" / "chapter" / "first"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")

    assert fuzz.question_paths_from_changed_files(
        [Path("README.md"), Path("questions/chapter/first/server.py")],
        tmp_path,
        ["README.md"],
    ) == [Path("questions/chapter/first")]


def test_shared_file_selects_every_question(tmp_path: Path) -> None:
    assert fuzz.question_paths_from_changed_files(
        [Path("serverFilesCourse/utils.py")], tmp_path
    ) == [Path("questions")]


def test_root_anchored_gitignore_pattern() -> None:
    assert fuzz.e2e_diff_ignored_files(
        [Path("README.md"), Path("docs/README.md")], ["/README.md"]
    ) == {Path("README.md")}


def test_later_gitignore_pattern_can_negate_earlier_pattern() -> None:
    assert fuzz.e2e_diff_ignored_files(
        [Path("uv.lock"), Path("required.lock")], ["*.lock", "!required.lock"]
    ) == {Path("uv.lock")}


def test_loads_diff_ignore_from_pyproject(tmp_path: Path) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.pl-e2e-test]
diffignore = ["/README.md", "*.lock", "!required.lock"]
""",
        encoding="utf-8",
    )

    assert fuzz.load_e2e_diff_ignore(config_path) == [
        "/README.md",
        "*.lock",
        "!required.lock",
    ]


@pytest.mark.parametrize(
    "contents",
    [
        "",
        "[tool.pytest.ini_options]\n",
        "[tool.pl-e2e-test]\n",
        "[tool.pl-e2e-test]\ndiffignore = []\n",
    ],
)
def test_missing_or_empty_diff_ignore_configuration_is_empty(
    tmp_path: Path, contents: str
) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(contents, encoding="utf-8")

    assert fuzz.load_e2e_diff_ignore(config_path) == []


def test_missing_pyproject_is_empty(tmp_path: Path) -> None:
    assert fuzz.load_e2e_diff_ignore(tmp_path / "pyproject.toml") == []


def test_invalid_pyproject_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text("[tool.pl-e2e-test\n", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid TOML"):
        fuzz.load_e2e_diff_ignore(config_path)


def test_unreadable_pyproject_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.mkdir()

    with pytest.raises(ValueError, match="Unable to read"):
        fuzz.load_e2e_diff_ignore(config_path)


@pytest.mark.parametrize(
    "configured_value",
    ['"README.md"', '["README.md", 1]'],
)
def test_diff_ignore_must_be_an_array_of_strings(
    tmp_path: Path, configured_value: str
) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        f"[tool.pl-e2e-test]\ndiffignore = {configured_value}\n",
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="must be an array of strings"):
        fuzz.load_e2e_diff_ignore(config_path)


def test_main_forwards_selected_questions_and_seed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    question = tmp_path / "questions" / "chapter" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pl-e2e-test]\ndiffignore = ["README.md"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        fuzz,
        "changed_files_between",
        lambda base, head, repository_root: [
            Path("README.md"),
            Path("questions/chapter/example/server.py"),
        ],
    )
    calls: list[tuple[list[str], Path]] = []

    def fake_run(arguments: list[str], *, course_root: Path, **kwargs: object) -> int:
        calls.append((arguments, course_root))
        return 0

    monkeypatch.setattr(fuzz, "run_tests", fake_run)

    result = fuzz.main(
        [
            "--course-root",
            str(tmp_path),
            "--config",
            "custom settings.toml",
            "--prairielearn-path",
            "/tmp/prairielearn",
            "--seed-count",
            "3",
            "--fuzz-seed",
            "12345",
            "-q",
        ]
    )

    assert result == 0
    assert calls == [
        (
            [
                "--config",
                "custom settings.toml",
                "--prairielearn-path",
                "/tmp/prairielearn",
                "--prairielearn-version",
                "a" * 40,
                "--seed-count",
                "3",
                "--fuzz-seed",
                "12345",
                "--question-path",
                "questions/chapter/example",
            ],
            tmp_path,
        )
    ]
    output = capsys.readouterr().out
    assert output == ""


def test_full_run_reason_is_logged_only_after_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        fuzz,
        "changed_files_between",
        lambda base, head, repository_root: [Path("serverFilesCourse/shared.py")],
    )
    monkeypatch.setattr(fuzz, "bootstrap_command", lambda *args, **kwargs: 7)

    assert fuzz.main(["--course-root", str(tmp_path)]) == 7
    assert "testing every question" not in capsys.readouterr().out

    monkeypatch.setattr(fuzz, "bootstrap_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        fuzz,
        "active_runtime",
        lambda: RuntimeContext(
            PrairieLearnIdentity(
                "https://example.test/PrairieLearn.git", "latest", "a" * 40
            ),
            tmp_path / "runtime",
            None,
        ),
    )
    monkeypatch.setattr(fuzz, "run_tests", lambda *args, **kwargs: 0)

    assert fuzz.main(["--course-root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.count("testing every question") == 1


def test_inherited_diff_selection_skips_git_recomputation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    selection = fuzz.DiffSelection((Path("questions/example"),))
    monkeypatch.setenv(
        fuzz.DIFF_SELECTION_ENV,
        fuzz.serialize_diff_selection(selection, "main", "HEAD", tmp_path),
    )
    monkeypatch.setattr(
        fuzz,
        "changed_files_between",
        lambda *args: pytest.fail("inherited selections must not rerun git diff"),
    )
    monkeypatch.setattr(fuzz, "run_tests", lambda *args, **kwargs: 0)

    assert fuzz.main(["--course-root", str(tmp_path)]) == 0


def test_main_reports_invalid_pyproject(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.pl-e2e-test\n", encoding="utf-8")

    assert fuzz.main(["--course-root", str(tmp_path)]) == 2

    assert "invalid TOML" in capsys.readouterr().err


def test_removed_diff_ignore_option_reports_migration(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert fuzz.main(["--e2ediffignore", ".question-e2e.diffignore"]) == 2

    error = capsys.readouterr().err
    assert "--e2ediffignore has been removed" in error
    assert "tool.pl-e2e-test.diffignore" in error


def test_main_uses_managed_cache_when_prairielearn_path_is_omitted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        fuzz,
        "changed_files_between",
        lambda base, head, repository_root: [Path("questions/example/server.py")],
    )
    calls: list[list[str]] = []

    def fake_run(arguments: list[str], *, course_root: Path, **kwargs: object) -> int:
        assert course_root == tmp_path
        calls.append(arguments)
        return 0

    monkeypatch.setattr(fuzz, "run_tests", fake_run)

    assert (
        fuzz.main(
            [
                "--course-root",
                str(tmp_path),
                "--seed-count",
                "2",
                "--fuzz-seed",
                "9876",
            ]
        )
        == 0
    )

    assert calls == [
        [
            "--prairielearn-version",
            "a" * 40,
            "--seed-count",
            "2",
            "--fuzz-seed",
            "9876",
            "--question-path",
            "questions/example",
        ]
    ]
    output = capsys.readouterr().out.splitlines()
    assert "E2E fuzz seed: 9876" in output
    replay = next(line for line in output if line.startswith("Replay"))
    assert replay == (
        "Replay with: pl-e2e-test diff --fuzz-seed 9876 "
        f"--prairielearn-version {'a' * 40}"
    )


def test_empty_diff_does_not_generate_a_seed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        fuzz, "changed_files_between", lambda base, head, repository_root: []
    )
    monkeypatch.setattr(
        fuzz.secrets,
        "randbits",
        lambda bits: pytest.fail("empty diff must not generate a fuzz seed"),
    )
    monkeypatch.setattr(
        fuzz,
        "bootstrap_command",
        lambda *args, **kwargs: pytest.fail("empty diff must not bootstrap a runtime"),
    )

    result = fuzz.main(
        [
            "--course-root",
            str(tmp_path),
            "--prairielearn-path",
            "/tmp/prairielearn",
        ]
    )

    assert result == 0
    assert "skipping end-to-end fuzz tests" in capsys.readouterr().out


def test_sharded_diff_requires_an_explicit_shared_seed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert fuzz.main(["--shard", "1/2"]) == 2
    assert "require an explicit shared --fuzz-seed" in capsys.readouterr().err


def test_sharded_diff_forwards_shard_report(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        fuzz,
        "changed_files_between",
        lambda base, head, repository_root: [Path("questions/example/server.py")],
    )
    calls: list[list[str]] = []

    def fake_run(arguments: list[str], *, course_root: Path, **kwargs: object) -> int:
        assert course_root == tmp_path
        calls.append(arguments)
        return 0

    monkeypatch.setattr(fuzz, "run_tests", fake_run)
    report = tmp_path / "one.pl-e2e-report.json"

    assert (
        fuzz.main(
            [
                "--course-root",
                str(tmp_path),
                "--fuzz-seed",
                "12345",
                "--shard",
                "1/3",
                "--shard-report",
                str(report),
            ]
        )
        == 0
    )
    assert calls == [
        [
            "--prairielearn-version",
            "a" * 40,
            "--shard",
            "1/3",
            "--shard-report",
            str(report),
            "--seed-count",
            "10",
            "--fuzz-seed",
            "12345",
            "--question-path",
            "questions/example",
        ]
    ]


def test_empty_sharded_diff_writes_a_successful_report(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        fuzz, "changed_files_between", lambda base, head, repository_root: []
    )
    identity_calls: list[tuple[str, Path | None]] = []

    def identity(options: RuntimeOptions) -> PrairieLearnIdentity:
        identity_calls.append((options.selector, options.prairielearn_path))
        return PrairieLearnIdentity(
            "https://example.test/selected.git", options.selector, "a" * 40
        )

    monkeypatch.setattr(fuzz, "resolve_identity", identity)
    report = tmp_path / "empty.pl-e2e-report.json"
    local = tmp_path / "PrairieLearn"

    assert (
        fuzz.main(
            [
                "--course-root",
                str(tmp_path),
                "--prairielearn-path",
                str(local),
                "--prairielearn-version",
                "release",
                "--fuzz-seed",
                "12345",
                "--shard",
                "2/3",
                "--shard-report",
                str(report),
            ]
        )
        == 0
    )

    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["exit_status"] == 0
    assert payload["shard"] == {"index": 2, "count": 3}
    assert payload["suite"]["full_nodeids"] == []
    assert payload["prairielearn"] == {
        "url": "https://example.test/selected.git",
        "selector": "release",
        "commit": "a" * 40,
    }
    assert identity_calls == [("release", local)]


def test_empty_sharded_diff_reports_identity_failure_as_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        fuzz, "changed_files_between", lambda base, head, repository_root: []
    )

    def fail_identity(options: RuntimeOptions) -> PrairieLearnIdentity:
        raise HarnessError(f"no Git source for {options.course_root}")

    monkeypatch.setattr(fuzz, "resolve_identity", fail_identity)

    assert (
        fuzz.main(
            [
                "--course-root",
                str(tmp_path),
                "--fuzz-seed",
                "1",
                "--shard",
                "1/2",
                "--shard-report",
                str(tmp_path / "empty.json"),
            ]
        )
        == 2
    )
    assert "no Git source" in capsys.readouterr().err


def test_empty_sharded_diff_reports_missing_distribution_as_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        fuzz, "changed_files_between", lambda base, head, repository_root: []
    )

    def fail_identity(options: RuntimeOptions) -> PrairieLearnIdentity:
        raise PackageNotFoundError("prairielearn")

    monkeypatch.setattr(fuzz, "resolve_identity", fail_identity)

    assert (
        fuzz.main(
            [
                "--course-root",
                str(tmp_path),
                "--fuzz-seed",
                "1",
                "--shard",
                "1/2",
                "--shard-report",
                str(tmp_path / "empty.json"),
            ]
        )
        == 2
    )
    error = capsys.readouterr().err
    assert "unable to identify PrairieLearn for shard report" in error
    assert "No package metadata was found for prairielearn" in error
    assert "Traceback" not in error


def test_empty_sharded_diff_reports_invalid_runtime_config_as_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pl-e2e-test]\nprairielearnVersion = 3\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        fuzz, "changed_files_between", lambda base, head, repository_root: []
    )

    assert (
        fuzz.main(
            [
                "--course-root",
                str(tmp_path),
                "--fuzz-seed",
                "1",
                "--shard",
                "1/2",
                "--shard-report",
                str(tmp_path / "empty.json"),
            ]
        )
        == 2
    )
    assert "prairielearnVersion must be a non-empty string" in capsys.readouterr().err
