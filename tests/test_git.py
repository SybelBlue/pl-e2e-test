from __future__ import annotations

import io
import subprocess
import tarfile
from pathlib import Path

import pytest

from pl_e2e_test._git import _GitFetchError, _SubprocessGitBackend


def git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def create_upstream(root: Path) -> tuple[Path, str]:
    upstream = root / "upstream"
    upstream.mkdir()
    git(upstream, "init", "--quiet", "--initial-branch=main")
    git(upstream, "config", "user.name", "PrairieLearn E2E Tests")
    git(upstream, "config", "user.email", "e2e@example.invalid")
    element = upstream / "apps/prairielearn/elements/pl-example"
    element.mkdir(parents=True)
    (element / "info.json").write_text('{"controller":"pl-example.py"}')
    schema = upstream / "apps/prairielearn/src/schemas/schemas/infoQuestion.json"
    schema.parent.mkdir(parents=True)
    schema.write_text('{"type":"object"}')
    git(upstream, "add", ".")
    git(upstream, "commit", "--quiet", "-m", "Add example element")
    return upstream, git(upstream, "rev-parse", "HEAD")


def test_subprocess_backend_manages_exact_revision(tmp_path: Path) -> None:
    upstream, commit = create_upstream(tmp_path)
    repository = tmp_path / "cache.git"
    backend = _SubprocessGitBackend()

    assert backend.is_repository(upstream)
    assert not backend.is_bare_repository(upstream)
    backend.initialize_bare(repository, str(upstream))
    assert backend.is_repository(repository)
    assert backend.is_bare_repository(repository)
    assert backend.origin_url(repository) == str(upstream)
    assert backend.cached_commits(repository) == ()

    backend.fetch_commit(repository, commit)

    assert backend.cached_commits(repository) == (commit,)
    assert backend.has_commit(repository, commit)
    archive = backend.archive_elements(repository, commit)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as contents:
        assert "elements/pl-example/info.json" in contents.getnames()
    assert backend.read_question_schema(repository, commit) == b'{"type":"object"}'


def test_subprocess_backend_hydrates_partial_clone_archives(tmp_path: Path) -> None:
    upstream, commit = create_upstream(tmp_path)
    git(upstream, "config", "uploadpack.allowFilter", "true")
    partial = tmp_path / "partial"
    subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--filter=blob:none",
            "--no-checkout",
            upstream.as_uri(),
            str(partial),
        ],
        check=True,
    )

    backend = _SubprocessGitBackend()
    archive = backend.archive_elements(partial, commit)

    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as contents:
        assert "elements/pl-example/info.json" in contents.getnames()
    assert backend.read_question_schema(partial, commit) == b'{"type":"object"}'


def test_subprocess_backend_reports_missing_revision(tmp_path: Path) -> None:
    upstream, _ = create_upstream(tmp_path)
    repository = tmp_path / "cache.git"
    backend = _SubprocessGitBackend()
    backend.initialize_bare(repository, str(upstream))

    with pytest.raises(_GitFetchError):
        backend.fetch_commit(repository, "f" * 40)
