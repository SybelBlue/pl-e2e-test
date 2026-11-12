from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

RELEASE_SCRIPT = Path(__file__).parents[1] / "scripts" / "release.sh"


def run(
    *args: str,
    cwd: Path,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        check=check,
        env=env,
        text=True,
        capture_output=True,
    )


def git(*args: str, cwd: Path) -> str:
    return run("git", *args, cwd=cwd).stdout.strip()


@dataclass(frozen=True)
class ReleaseRepository:
    path: Path
    remote: Path
    environment: dict[str, str]
    uv_log: Path
    gh_log: Path
    release_check_log: Path


def write_fake_uv(path: Path) -> None:
    path.write_text(
        f"""#!{sys.executable}
import os
import re
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_UV_LOG"]).open("a") as log:
    print(" ".join(args), file=log)

project = Path("pyproject.toml")
match = re.search(r'^version = "([^"]+)"$', project.read_text(), re.MULTILINE)
if match is None:
    raise SystemExit("missing project version")
current = match.group(1)

if args == ["version", "--short"]:
    print(current)
    raise SystemExit(0)

if len(args) >= 3 and args[:2] == ["version", "--bump"]:
    mode = args[2]
    major, minor, patch = map(int, re.fullmatch(r"(\\d+)\\.(\\d+)\\.(\\d+)", current).groups())
    if mode == "major":
        computed = f"{{major + 1}}.0.0"
    elif mode == "minor":
        computed = f"{{major}}.{{minor + 1}}.0"
    elif mode == "patch":
        computed = f"{{major}}.{{minor}}.{{patch + 1}}"
    else:
        raise SystemExit(f"unsupported bump: {{mode}}")
    computed = os.environ.get("FAKE_NEXT_VERSION", computed)
    if "--dry-run" in args:
        print(computed)
        raise SystemExit(0)
    project.write_text(project.read_text().replace(f'version = "{{current}}"', f'version = "{{computed}}"'))
    lockfile = Path("uv.lock")
    lockfile.write_text(lockfile.read_text().replace(f'version = "{{current}}"', f'version = "{{computed}}"'))
    print(computed)
    raise SystemExit(0)

raise SystemExit(f"unsupported fake uv invocation: {{args}}")
"""
    )
    path.chmod(0o755)


def write_fake_gh(path: Path) -> None:
    path.write_text(
        f"""#!{sys.executable}
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_GH_LOG"]).open("a") as log:
    print(" ".join(args), file=log)

if args[:2] == ["auth", "status"]:
    raise SystemExit(1 if os.environ.get("FAKE_GH_AUTH_FAIL") else 0)
if args[:2] == ["workflow", "view"]:
    raise SystemExit(1 if os.environ.get("FAKE_GH_WORKFLOW_FAIL") else 0)
if args[:2] == ["workflow", "run"]:
    raise SystemExit(0)
if args[:2] == ["run", "list"]:
    if os.environ.get("FAKE_GH_NO_RUN"):
        raise SystemExit(0)
    ids = os.environ.get("FAKE_GH_RUN_IDS", "101").split(",")
    state_path = Path(os.environ["FAKE_GH_STATE"])
    index = int(state_path.read_text()) if state_path.exists() else 0
    run_id = ids[min(index, len(ids) - 1)]
    state_path.write_text(str(index + 1))
    print(f"{{run_id}} completed success https://github.example/actions/runs/{{run_id}}")
    raise SystemExit(0)
if args[:2] == ["run", "watch"]:
    raise SystemExit(1 if os.environ.get("FAKE_GH_WATCH_FAIL") else 0)
if args[:2] == ["repo", "view"]:
    if "nameWithOwner" in args:
        print("SybelBlue/pl-e2e-test")
    else:
        print("https://github.example/SybelBlue/pl-e2e-test")
    raise SystemExit(0)
raise SystemExit(f"unsupported fake gh invocation: {{args}}")
"""
    )
    path.chmod(0o755)


def prepare_release_repository(tmp_path: Path) -> ReleaseRepository:
    remote = tmp_path / "origin.git"
    repository = tmp_path / "project"
    fake_bin = tmp_path / "bin"
    uv_log = tmp_path / "uv.log"
    gh_log = tmp_path / "gh.log"
    gh_state = tmp_path / "gh-state"
    release_check_log = tmp_path / "release-check.log"

    fake_bin.mkdir()
    write_fake_uv(fake_bin / "uv")
    write_fake_gh(fake_bin / "gh")

    run("git", "init", "--bare", str(remote), cwd=tmp_path)
    run("git", "init", "--initial-branch=main", str(repository), cwd=tmp_path)
    git("config", "user.name", "Release Test", cwd=repository)
    git("config", "user.email", "release@example.invalid", cwd=repository)
    git("remote", "add", "origin", str(remote), cwd=repository)

    (repository / ".github" / "workflows").mkdir(parents=True)
    (repository / ".github" / "workflows" / "publish.yml").write_text("name: Publish\n")
    (repository / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "0.3.4"\n'
    )
    (repository / "uv.lock").write_text(
        '[[package]]\nname = "example"\nversion = "0.3.4"\n'
    )
    (repository / "Makefile").write_text(
        'release-check:\n\t@printf "checked\\n" >> "$$RELEASE_CHECK_LOG"\n'
    )
    git("add", ".", cwd=repository)
    git("commit", "-m", "v0.3.4", cwd=repository)
    git("tag", "-a", "v0.3.4", "-m", "v0.3.4", cwd=repository)
    git("push", "--set-upstream", "origin", "main", "v0.3.4", cwd=repository)

    (repository / "feature.txt").write_text("feature\n")
    git("add", "feature.txt", cwd=repository)
    git("commit", "-m", "Add feature", cwd=repository)
    git("push", "origin", "main", cwd=repository)

    environment = os.environ | {
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "UV": str(fake_bin / "uv"),
        "GH": str(fake_bin / "gh"),
        "FAKE_UV_LOG": str(uv_log),
        "FAKE_GH_LOG": str(gh_log),
        "FAKE_GH_STATE": str(gh_state),
        "RELEASE_CHECK_LOG": str(release_check_log),
        "PUBLISH_POLL_ATTEMPTS": "1",
        "PUBLISH_POLL_INTERVAL": "0",
    }
    return ReleaseRepository(
        repository,
        remote,
        environment,
        uv_log,
        gh_log,
        release_check_log,
    )


def prepare_current_release(
    repository: ReleaseRepository, version: str = "0.3.5"
) -> str:
    path = repository.path
    for filename in ("pyproject.toml", "uv.lock"):
        file = path / filename
        file.write_text(
            file.read_text().replace('version = "0.3.4"', f'version = "{version}"')
        )
    git("add", "pyproject.toml", "uv.lock", cwd=path)
    git("commit", "-m", f"Prepare v{version}", cwd=path)
    git("push", "origin", "main", cwd=path)
    return git("rev-parse", "HEAD", cwd=path)


def publish(
    repository: ReleaseRepository,
    mode: str,
    *,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return run(
        "bash",
        str(RELEASE_SCRIPT),
        mode,
        cwd=repository.path,
        check=False,
        env=environment or repository.environment,
    )


def test_patch_release_bumps_version_tags_pushes_and_watches(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)

    result = publish(repository, "patch")

    assert result.returncode == 0, result.stderr
    release_commit = git("rev-parse", "HEAD", cwd=repository.path)
    assert git("log", "-1", "--format=%s", cwd=repository.path) == "v0.3.5"
    assert 'version = "0.3.5"' in (repository.path / "pyproject.toml").read_text()
    assert 'version = "0.3.5"' in (repository.path / "uv.lock").read_text()
    assert git("rev-parse", "v0.3.5^{}", cwd=repository.path) == release_commit
    assert (
        git(
            "--git-dir",
            str(repository.remote),
            "rev-parse",
            "refs/heads/main",
            cwd=tmp_path,
        )
        == release_commit
    )
    assert (
        git(
            "--git-dir",
            str(repository.remote),
            "rev-parse",
            "refs/tags/v0.3.5^{}",
            cwd=tmp_path,
        )
        == release_commit
    )
    assert repository.release_check_log.read_text() == "checked\n"
    assert "version --bump patch" in repository.uv_log.read_text()
    gh_log = repository.gh_log.read_text()
    assert "run list --workflow publish.yml" in gh_log
    assert "--event push" in gh_log
    assert "run watch 101" in gh_log
    assert "Published v0.3.5" in result.stdout
    assert "https://pypi.org/project/pl-e2e-test/0.3.5/" in result.stdout


def test_current_release_tags_synchronized_prebumped_commit(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    release_commit = prepare_current_release(repository)

    result = publish(repository, "current")

    assert result.returncode == 0, result.stderr
    assert git("rev-parse", "HEAD", cwd=repository.path) == release_commit
    assert git("rev-parse", "v0.3.5^{}", cwd=repository.path) == release_commit
    assert "version --bump" not in repository.uv_log.read_text()
    assert repository.release_check_log.read_text() == "checked\n"


def test_current_release_supports_prebumped_release_candidate(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    release_commit = prepare_current_release(repository, "0.4.0rc1")

    result = publish(repository, "current")

    assert result.returncode == 0, result.stderr
    assert git("rev-parse", "HEAD", cwd=repository.path) == release_commit
    assert git("rev-parse", "v0.4.0rc1^{}", cwd=repository.path) == release_commit
    assert "Published v0.4.0rc1" in result.stdout


def test_dry_run_checks_without_changing_files_refs_or_remote(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    original_commit = git("rev-parse", "HEAD", cwd=repository.path)
    environment = repository.environment | {"DRY_RUN": "1"}

    result = publish(repository, "patch", environment=environment)

    assert result.returncode == 0, result.stderr
    assert git("rev-parse", "HEAD", cwd=repository.path) == original_commit
    assert 'version = "0.3.4"' in (repository.path / "pyproject.toml").read_text()
    assert git("tag", "--list", "v0.3.5", cwd=repository.path) == ""
    remote_tag = run(
        "git",
        "--git-dir",
        str(repository.remote),
        "rev-parse",
        "--verify",
        "refs/tags/v0.3.5",
        cwd=tmp_path,
        check=False,
    )
    assert remote_tag.returncode != 0
    assert repository.release_check_log.read_text() == "checked\n"
    assert "[dry run]" in result.stdout
    assert "workflow run" not in repository.gh_log.read_text()


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        ("wrong_branch", "Not on main."),
        ("dirty", "Working tree is not clean."),
        ("diverged", "main is not in sync with origin/main."),
        ("missing_auth", "gh is not logged in."),
        ("missing_workflow", "publish.yml is not available on GitHub."),
    ],
)
def test_release_preflight_failures(tmp_path: Path, setup: str, expected: str):
    repository = prepare_release_repository(tmp_path)
    environment = repository.environment
    if setup == "wrong_branch":
        git("switch", "-c", "feature", cwd=repository.path)
    elif setup == "dirty":
        (repository.path / "feature.txt").write_text("dirty\n")
    elif setup == "diverged":
        (repository.path / "local.txt").write_text("local\n")
        git("add", "local.txt", cwd=repository.path)
        git("commit", "-m", "Local only", cwd=repository.path)
    elif setup == "missing_auth":
        environment |= {"FAKE_GH_AUTH_FAIL": "1"}
    elif setup == "missing_workflow":
        environment |= {"FAKE_GH_WORKFLOW_FAIL": "1"}

    result = publish(repository, "patch", environment=environment)

    assert result.returncode == 1
    assert expected in result.stderr
    assert not repository.release_check_log.exists()


def test_release_rejects_existing_tag(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    git("tag", "-a", "v0.3.5", "-m", "collision", cwd=repository.path)
    git("push", "origin", "v0.3.5", cwd=repository.path)

    result = publish(repository, "patch")

    assert result.returncode == 1
    assert "Tag v0.3.5 already exists locally." in result.stderr


def test_release_rejects_existing_remote_only_tag(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    git("tag", "-a", "v0.3.5", "-m", "collision", cwd=repository.path)
    git("push", "origin", "v0.3.5", cwd=repository.path)
    git("tag", "--delete", "v0.3.5", cwd=repository.path)

    result = publish(repository, "patch")

    assert result.returncode == 1
    assert "Tag v0.3.5 already exists on origin." in result.stderr


def test_release_rejects_version_older_than_latest_tag(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    git("tag", "-a", "v0.4.0", "-m", "future", cwd=repository.path)
    git("push", "origin", "v0.4.0", cwd=repository.path)

    result = publish(repository, "patch")

    assert result.returncode == 1
    assert (
        "Version 0.3.5 must be newer than the latest release, 0.4.0." in result.stderr
    )


def test_release_reports_missing_workflow_run_with_recovery_command(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    environment = repository.environment | {"FAKE_GH_NO_RUN": "1"}

    result = publish(repository, "patch", environment=environment)

    assert result.returncode == 1
    assert "No new publish.yml run appeared for v0.3.5." in result.stderr
    assert "Retry: make publish-pypi" in result.stderr


def test_release_reports_failed_workflow_watch(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    environment = repository.environment | {"FAKE_GH_WATCH_FAIL": "1"}

    result = publish(repository, "patch", environment=environment)

    assert result.returncode == 1
    assert "Trusted PyPI publishing failed." in result.stderr
    assert "New run: make publish-pypi" in result.stderr


def test_resume_dispatches_and_watches_a_new_run_for_existing_tag(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    release_commit = prepare_current_release(repository)
    git("tag", "-a", "v0.3.5", "-m", "v0.3.5", cwd=repository.path)
    git("push", "origin", "v0.3.5", cwd=repository.path)
    environment = repository.environment | {"FAKE_GH_RUN_IDS": "100,101"}

    result = publish(repository, "--resume-pypi", environment=environment)

    assert result.returncode == 0, result.stderr
    assert git("rev-parse", "HEAD", cwd=repository.path) == release_commit
    gh_log = repository.gh_log.read_text()
    assert (
        "workflow run publish.yml --ref main -f release_tag=v0.3.5 "
        "-f runner=github-hosted" in gh_log
    )
    assert "run watch 101" in gh_log
    assert "Published v0.3.5" in result.stdout


def test_resume_can_select_self_hosted_runner(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    prepare_current_release(repository)
    git("tag", "-a", "v0.3.5", "-m", "v0.3.5", cwd=repository.path)
    git("push", "origin", "v0.3.5", cwd=repository.path)
    environment = repository.environment | {
        "FAKE_GH_RUN_IDS": "100,101",
        "PUBLISH_RUNNER": "self-hosted",
    }

    result = publish(repository, "--resume-pypi", environment=environment)

    assert result.returncode == 0, result.stderr
    assert "-f runner=self-hosted" in repository.gh_log.read_text()


def test_resume_dry_run_does_not_fetch_or_dispatch_existing_tag(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    prepare_current_release(repository)
    git("tag", "-a", "v0.3.5", "-m", "v0.3.5", cwd=repository.path)
    git("push", "origin", "v0.3.5", cwd=repository.path)
    git("tag", "--delete", "v0.3.5", cwd=repository.path)
    original_refs = git("show-ref", cwd=repository.path)
    environment = repository.environment | {"DRY_RUN": "1"}

    result = publish(repository, "--resume-pypi", environment=environment)

    assert result.returncode == 0, result.stderr
    assert git("show-ref", cwd=repository.path) == original_refs
    assert "workflow run publish.yml" not in repository.gh_log.read_text()
    assert "[dry run]" in result.stdout


def test_release_rejects_unknown_mode(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)

    result = publish(repository, "banana")

    assert result.returncode == 2
    assert "current|patch|minor|major" in result.stderr


def test_release_rejects_unknown_runner(tmp_path: Path):
    repository = prepare_release_repository(tmp_path)
    environment = repository.environment | {"PUBLISH_RUNNER": "somewhere-else"}

    result = publish(repository, "--resume-pypi", environment=environment)

    assert result.returncode == 2
    assert "PUBLISH_RUNNER must be github-hosted or self-hosted." in result.stderr
