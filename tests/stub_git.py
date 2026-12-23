"""pyfakefs-compatible Git test double."""

from __future__ import annotations

import io
import tarfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pl_e2e_test._git import _GitError, _GitFetchError

_FileContents = str | bytes


@dataclass(slots=True)
class _StubGitBackend:
    snapshots: dict[tuple[str, str], dict[str, _FileContents]] = field(
        default_factory=dict
    )
    fetch_failures: set[tuple[str, str]] = field(default_factory=set)
    archive_failures: set[tuple[str, str]] = field(default_factory=set)
    initializations: list[tuple[Path, str]] = field(default_factory=list)
    fetches: list[tuple[Path, str]] = field(default_factory=list)
    archives: list[tuple[Path, str]] = field(default_factory=list)
    runtime_archives: list[tuple[Path, str]] = field(default_factory=list)
    schema_reads: list[tuple[Path, str]] = field(default_factory=list)
    schema_failures: set[tuple[str, str]] = field(default_factory=set)
    archive_delay: float = 0
    schema_delay: float = 0
    maximum_active_archives: int = 0
    _active_archives: int = 0
    _state_lock: threading.Lock = field(default_factory=threading.Lock)

    def register_revision(
        self, url: str, commit: str, files: Mapping[str, _FileContents]
    ) -> None:
        self.snapshots[(url, commit)] = dict(files)

    def create_repository(
        self,
        repository: Path,
        url: str,
        commits: tuple[str, ...] = (),
        *,
        bare: bool,
    ) -> None:
        repository.mkdir(parents=True)
        (repository / ".stub-git-url").write_text(url)
        (repository / ".stub-git-bare").write_text("true" if bare else "false")
        for commit in commits:
            path = self._commit_path(repository, commit)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def is_repository(self, repository: Path) -> bool:
        return (repository / ".stub-git-url").is_file()

    def is_bare_repository(self, repository: Path) -> bool:
        self._require_repository(repository)
        return (repository / ".stub-git-bare").read_text() == "true"

    def origin_url(self, repository: Path) -> str:
        self._require_repository(repository)
        return (repository / ".stub-git-url").read_text()

    def has_commit(self, repository: Path, commit: str) -> bool:
        self._require_repository(repository)
        return self._commit_path(repository, commit).is_file()

    def initialize_bare(self, repository: Path, url: str) -> None:
        self.initializations.append((repository, url))
        self.create_repository(repository, url, bare=True)

    def fetch_commit(self, repository: Path, commit: str) -> None:
        url = self.origin_url(repository)
        self.fetches.append((repository, commit))
        if (url, commit) in self.fetch_failures or (url, commit) not in self.snapshots:
            raise _GitFetchError(f"Could not fetch {commit}")
        path = self._commit_path(repository, commit)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def archive_elements(self, repository: Path, commit: str) -> bytes:
        return self._archive_registered(repository, commit, runtime=False)

    def archive_runtime(self, repository: Path, commit: str) -> bytes:
        return self._archive_registered(repository, commit, runtime=True)

    def read_question_schema(self, repository: Path, commit: str) -> bytes:
        url = self.origin_url(repository)
        self.schema_reads.append((repository, commit))
        if not self.has_commit(repository, commit):
            raise _GitError(f"Revision {commit} is missing")
        if (url, commit) in self.schema_failures:
            raise _GitError("infoQuestion.json is missing")
        if self.schema_delay:
            time.sleep(self.schema_delay)
        return b"{}"

    def _archive_registered(
        self, repository: Path, commit: str, *, runtime: bool
    ) -> bytes:
        url = self.origin_url(repository)
        (self.runtime_archives if runtime else self.archives).append(
            (repository, commit)
        )
        if not self.has_commit(repository, commit):
            raise _GitError(f"Revision {commit} is missing")
        if (url, commit) in self.archive_failures:
            raise _GitError("Archive hydration failed")
        files = self.snapshots.get((url, commit))
        if files is None:
            raise _GitError(f"No snapshot for {commit}")

        with self._state_lock:
            self._active_archives += 1
            self.maximum_active_archives = max(
                self.maximum_active_archives, self._active_archives
            )
        try:
            if self.archive_delay:
                time.sleep(self.archive_delay)
            return self._archive(files, runtime=runtime)
        finally:
            with self._state_lock:
                self._active_archives -= 1

    @staticmethod
    def _commit_path(repository: Path, commit: str) -> Path:
        return repository / ".stub-git-commits" / commit

    def _require_repository(self, repository: Path) -> None:
        if not self.is_repository(repository):
            raise _GitError(f"Not a Git repository: {repository}")

    def cached_commits(self, repository: Path) -> tuple[str, ...]:
        self._require_repository(repository)
        root = repository / ".stub-git-commits"
        if not root.is_dir():
            return ()
        return tuple(sorted(entry.name for entry in root.iterdir() if entry.is_file()))

    @staticmethod
    def _archive(files: Mapping[str, _FileContents], *, runtime: bool = False) -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:") as archive:
            roots = ("elements", "python") if runtime else ("elements",)
            for root in roots:
                directory = tarfile.TarInfo(root)
                directory.type = tarfile.DIRTYPE
                directory.mode = 0o755
                archive.addfile(directory)
            if runtime:
                pyproject = b"[project]\nname='prairielearn'\nversion='0.0.0'\n"
                entry = tarfile.TarInfo("python/pyproject.toml")
                entry.size = len(pyproject)
                entry.mode = 0o644
                archive.addfile(entry, io.BytesIO(pyproject))
            for relative_path, contents in files.items():
                data = contents.encode() if isinstance(contents, str) else contents
                entry = tarfile.TarInfo(f"elements/{relative_path}")
                entry.size = len(data)
                entry.mode = 0o644
                archive.addfile(entry, io.BytesIO(data))
        return buffer.getvalue()
