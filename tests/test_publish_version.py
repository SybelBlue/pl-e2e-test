from __future__ import annotations

import os
import subprocess
from pathlib import Path

PUBLISH_SCRIPT = Path(__file__).parents[1] / "scripts" / "publish-version.sh"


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


def prepare_release_repository(
    tmp_path: Path, *, push_version_bump: bool = False
) -> tuple[Path, Path, dict[str, str], Path]:
    remote = tmp_path / "origin.git"
    repository = tmp_path / "project"
    fake_uv = tmp_path / "fake-uv"
    uv_log = tmp_path / "uv.log"

    run("git", "init", "--bare", str(remote), cwd=tmp_path)
    run("git", "init", "--initial-branch=main", str(repository), cwd=tmp_path)
    git("config", "user.name", "Release Test", cwd=repository)
    git("config", "user.email", "release@example.invalid", cwd=repository)
    git("remote", "add", "origin", str(remote), cwd=repository)

    (repository / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "0.3.4"\n'
    )
    (repository / "uv.lock").write_text("version = '0.3.4'\n")
    git("add", "pyproject.toml", "uv.lock", cwd=repository)
    git("commit", "-m", "Initial release", cwd=repository)
    git("push", "--set-upstream", "origin", "main", cwd=repository)

    (repository / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "0.4.0"\n'
    )
    (repository / "uv.lock").write_text("version = '0.4.0'\n")
    git("add", "pyproject.toml", "uv.lock", cwd=repository)
    git("commit", "-m", "Prepare 0.4.0", cwd=repository)
    if push_version_bump:
        git("push", "origin", "main", cwd=repository)

    fake_uv.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "${FAKE_UV_LOG}"
if [[ -n "${FAKE_UV_FAIL_ON:-}" && "$*" == "${FAKE_UV_FAIL_ON}" ]]; then
  exit 1
fi
if [[ "${1:-}" == version && "${2:-}" == --short ]]; then
  printf '%s\\n' "${FAKE_CURRENT_VERSION}"
fi
"""
    )
    fake_uv.chmod(0o755)
    environment = os.environ | {
        "UV": str(fake_uv),
        "FAKE_CURRENT_VERSION": "0.4.0",
        "FAKE_UV_LOG": str(uv_log),
    }
    return repository, remote, environment, uv_log


def publish(
    repository: Path, environment: dict[str, str], *, allow_prebumped: bool
) -> subprocess.CompletedProcess[str]:
    environment = environment | {
        "ALLOW_PREBUMPED_VERSION": "1" if allow_prebumped else "0"
    }
    return run(
        "bash",
        str(PUBLISH_SCRIPT),
        "0.4.0",
        "origin",
        cwd=repository,
        check=False,
        env=environment,
    )


def test_publish_version_can_tag_an_unpushed_prebumped_commit(tmp_path: Path):
    repository, remote, environment, uv_log = prepare_release_repository(tmp_path)
    release_commit = git("rev-parse", "HEAD", cwd=repository)

    result = publish(repository, environment, allow_prebumped=True)

    assert result.returncode == 0, result.stderr
    assert git("rev-parse", "HEAD", cwd=repository) == release_commit
    assert git(
        "--git-dir", str(remote), "rev-parse", "refs/heads/main", cwd=tmp_path
    ) == (release_commit)
    assert (
        git("--git-dir", str(remote), "rev-parse", "refs/tags/v0.4.0^{}", cwd=tmp_path)
        == release_commit
    )
    assert "version 0.4.0" not in uv_log.read_text().splitlines()
    assert uv_log.read_text().splitlines()[1:3] == [
        "python install 3.13",
        "sync --locked --python 3.13",
    ]
    assert "run --python 3.13 python scripts/smoke_dist.py" in (
        uv_log.read_text().splitlines()
    )
    assert "Published v0.4.0" in result.stdout


def test_publish_version_requires_explicit_prebumped_bypass(tmp_path: Path):
    repository, _remote, environment, _uv_log = prepare_release_repository(tmp_path)

    result = publish(repository, environment, allow_prebumped=False)

    assert result.returncode == 1
    assert "Version 0.4.0 must be newer than the latest version, 0.4.0." in (
        result.stderr
    )


def test_publish_version_rejects_pushed_prebumped_commit(tmp_path: Path):
    repository, _remote, environment, _uv_log = prepare_release_repository(
        tmp_path, push_version_bump=True
    )

    result = publish(repository, environment, allow_prebumped=True)

    assert result.returncode == 1
    assert "prebumped-version bypass requires an unpushed commit" in result.stderr


def test_publish_version_does_not_tag_when_locked_sync_fails(tmp_path: Path):
    repository, remote, environment, uv_log = prepare_release_repository(tmp_path)
    release_commit = git("rev-parse", "HEAD", cwd=repository)
    environment["FAKE_UV_FAIL_ON"] = "sync --locked --python 3.13"

    result = publish(repository, environment, allow_prebumped=True)

    assert result.returncode == 1
    assert git("rev-parse", "HEAD", cwd=repository) == release_commit
    assert (
        run(
            "git",
            "--git-dir",
            str(remote),
            "rev-parse",
            "--verify",
            "refs/tags/v0.4.0",
            cwd=tmp_path,
            check=False,
        ).returncode
        != 0
    )
    assert uv_log.read_text().splitlines()[-1] == "sync --locked --python 3.13"
