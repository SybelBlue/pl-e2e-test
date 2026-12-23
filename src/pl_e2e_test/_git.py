"""Git operations used by the PrairieLearn repository cache."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Protocol

_CACHE_REF_PREFIX = "refs/prairielearn-e2e/commits"
_FULL_COMMIT = re.compile(r"[0-9a-fA-F]{40}")


class _GitError(RuntimeError):
    """Raised when a required Git operation cannot be completed."""


class _GitFetchError(_GitError):
    """Raised when an exact revision cannot be fetched."""


class _GitBackend(Protocol):  # noqa: PYI046 - used by repository.py and test doubles
    def is_repository(self, repository: Path) -> bool: ...

    def is_bare_repository(self, repository: Path) -> bool: ...

    def origin_url(self, repository: Path) -> str: ...

    def has_commit(self, repository: Path, commit: str) -> bool: ...

    def initialize_bare(self, repository: Path, url: str) -> None: ...

    def fetch_commit(self, repository: Path, commit: str) -> None: ...

    def archive_elements(self, repository: Path, commit: str) -> bytes: ...

    def archive_runtime(self, repository: Path, commit: str) -> bytes: ...

    def read_question_schema(self, repository: Path, commit: str) -> bytes: ...

    def cached_commits(self, repository: Path) -> tuple[str, ...]: ...


def _run(
    arguments: list[str],
    *,
    stdout: int | None = None,
    check: bool = True,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            arguments,
            check=check,
            stdout=stdout,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
        )
    except FileNotFoundError as exc:
        raise _GitError("Required command not found: git") from exc
    except subprocess.CalledProcessError as exc:
        detail = (
            exc.stderr.decode(errors="replace").strip()
            if exc.stderr
            else f"exit status {exc.returncode}"
        )
        raise _GitError(f"Git command failed: {detail}") from exc


class _SubprocessGitBackend:
    """Git backend implemented with the command-line client."""

    def is_repository(self, repository: Path) -> bool:
        result = _run(
            ["git", "-C", str(repository), "rev-parse", "--git-dir"],
            stdout=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0

    def is_bare_repository(self, repository: Path) -> bool:
        result = _run(
            ["git", "-C", str(repository), "rev-parse", "--is-bare-repository"],
            stdout=subprocess.PIPE,
        )
        return result.stdout.strip() == b"true"

    def origin_url(self, repository: Path) -> str:
        result = _run(
            ["git", "-C", str(repository), "remote", "get-url", "origin"],
            stdout=subprocess.PIPE,
        )
        return result.stdout.decode(errors="replace").strip()

    def has_commit(self, repository: Path, commit: str) -> bool:
        result = _run(
            [
                "git",
                "-C",
                str(repository),
                "cat-file",
                "-e",
                f"{commit}^{{commit}}",
            ],
            stdout=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0

    def initialize_bare(self, repository: Path, url: str) -> None:
        _run(
            ["git", "init", "--bare", str(repository)],
            stdout=subprocess.DEVNULL,
        )
        _run(["git", "-C", str(repository), "remote", "add", "origin", url])
        _run(
            [
                "git",
                "-C",
                str(repository),
                "config",
                "remote.origin.promisor",
                "true",
            ]
        )
        _run(
            [
                "git",
                "-C",
                str(repository),
                "config",
                "remote.origin.partialclonefilter",
                "blob:none",
            ]
        )

    def fetch_commit(self, repository: Path, commit: str) -> None:
        reference = f"{_CACHE_REF_PREFIX}/{commit}"
        arguments = [
            "git",
            "-C",
            str(repository),
            "fetch",
            "--no-tags",
            "--depth=1",
            "--filter=blob:none",
            "origin",
            f"{commit}:{reference}",
        ]
        result = _run(arguments, check=False)
        if result.returncode == 0:
            return
        detail = (
            result.stderr.decode(errors="replace").strip()
            if result.stderr
            else f"exit status {result.returncode}"
        )
        raise _GitFetchError(f"Git fetch failed: {detail}")

    def archive_elements(self, repository: Path, commit: str) -> bytes:
        return self._archive(repository, commit, "elements")

    def archive_runtime(self, repository: Path, commit: str) -> bytes:
        return self._archive(
            repository,
            commit,
            "elements",
            "python",
        )

    def read_question_schema(self, repository: Path, commit: str) -> bytes:
        result = _run(
            [
                "git",
                "-C",
                str(repository),
                "show",
                f"{commit}:apps/prairielearn/src/schemas/schemas/infoQuestion.json",
            ],
            stdout=subprocess.PIPE,
        )
        return result.stdout

    def _archive(
        self,
        repository: Path,
        commit: str,
        *paths: str,
    ) -> bytes:
        result = _run(
            [
                "git",
                "-C",
                str(repository),
                "archive",
                "--format=tar",
                f"{commit}:apps/prairielearn",
                *paths,
            ],
            stdout=subprocess.PIPE,
        )
        return result.stdout

    def cached_commits(self, repository: Path) -> tuple[str, ...]:
        result = _run(
            [
                "git",
                "-C",
                str(repository),
                "for-each-ref",
                "--format=%(objectname)",
                _CACHE_REF_PREFIX,
            ],
            stdout=subprocess.PIPE,
        )
        return tuple(
            sorted(
                {
                    line.decode(errors="replace").strip().lower()
                    for line in result.stdout.splitlines()
                    if line.strip()
                }
            )
        )
