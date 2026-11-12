"""Resolve and materialize the PrairieLearn source used by the harness."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
import time
import tomllib
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from importlib.metadata import distribution
from pathlib import Path
from typing import Protocol, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from filelock import FileLock, Timeout
from platformdirs import user_cache_path

from ._git import (
    _FULL_COMMIT,
    _GitBackend,
    _GitError,
    _GitFetchError,
    _SubprocessGitBackend,
)
from .errors import HarnessError

_CACHE_LOCK_TIMEOUT_SECONDS = 120
_RUNTIME_CACHE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
_UV_GIT_QUERY_PARAMETERS = frozenset({"branch", "rev", "subdirectory", "tag"})
_Result = TypeVar("_Result")


class _LockFactory(Protocol):
    def __call__(
        self, path: Path, timeout: float
    ) -> AbstractContextManager[object]: ...


@dataclass(frozen=True, slots=True)
class PrairieLearnSource:
    """The exact Git source installed in the current Python environment."""

    url: str
    commit: str


@dataclass(frozen=True, slots=True)
class MaterializedRuntime:
    """Selected PrairieLearn Python package and core elements."""

    python_path: Path
    elements_path: Path


@dataclass(frozen=True, slots=True)
class CachedPrairieLearnRepository:
    url: str
    path: Path
    commits: tuple[str, ...]
    runtime_ready: frozenset[str]


def _valid_source(url: object, commit: object) -> PrairieLearnSource | None:
    if not isinstance(url, str) or not url:
        return None
    if not isinstance(commit, str) or _FULL_COMMIT.fullmatch(commit) is None:
        return None
    return PrairieLearnSource(url=url, commit=commit.lower())


def _source_from_direct_url() -> PrairieLearnSource | None:
    direct_url = distribution("prairielearn").read_text("direct_url.json")
    if not direct_url:
        return None
    try:
        parsed = json.loads(direct_url)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    vcs_info = parsed.get("vcs_info")
    if not isinstance(vcs_info, dict) or vcs_info.get("vcs") != "git":
        return None
    return _valid_source(parsed.get("url"), vcs_info.get("commit_id"))


def _remote_url(git_source: str) -> str:
    parsed = urlsplit(git_source)
    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if key not in _UV_GIT_QUERY_PARAMETERS
        ]
    )
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))


def _source_from_lock(course_root: Path) -> PrairieLearnSource | None:
    try:
        lock = tomllib.loads((course_root / "uv.lock").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    for package in lock.get("package", []):
        if not isinstance(package, dict) or package.get("name") != "prairielearn":
            continue
        source = package.get("source")
        if not isinstance(source, dict):
            return None
        git_source = source.get("git")
        if not isinstance(git_source, str):
            return None
        parsed = urlsplit(git_source)
        return _valid_source(_remote_url(git_source), parsed.fragment)
    return None


def installed_prairielearn_source(course_root: Path) -> PrairieLearnSource:
    """Return the exact PrairieLearn Git source used by this environment."""

    source = _source_from_direct_url() or _source_from_lock(course_root)
    if source is None:
        raise HarnessError(
            "Could not determine the installed PrairieLearn Git source and revision"
        )
    return source


def _file_lock(path: Path, timeout: float) -> AbstractContextManager[object]:
    return FileLock(path, timeout=timeout)


def _default_cache_root() -> Path:
    return user_cache_path("pl-e2e-test", appauthor=False) / "prairielearn"


def _cache_path(url: str, root: Path) -> Path:
    source_key = hashlib.sha256(url.encode()).hexdigest()
    return root / f"{source_key}.git"


def _runtime_ready_commits(path: Path) -> frozenset[str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return frozenset()
    except (OSError, UnicodeError, json.JSONDecodeError):
        return frozenset()
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        return frozenset()
    commits = raw.get("commits")
    if not isinstance(commits, list) or not all(
        isinstance(commit, str) and _FULL_COMMIT.fullmatch(commit) is not None
        for commit in commits
    ):
        return frozenset()
    return frozenset(commit.lower() for commit in commits)


@dataclass(slots=True)
class PrairieLearnRepository:
    """Materialize one installed PrairieLearn source from a cache or override."""

    source: PrairieLearnSource
    cache_root: Path | None = field(default=None, kw_only=True)
    _git: _GitBackend = field(
        default_factory=_SubprocessGitBackend,
        repr=False,
        compare=False,
        kw_only=True,
    )
    _lock_factory: _LockFactory = field(
        default=_file_lock,
        repr=False,
        compare=False,
        kw_only=True,
    )

    @property
    def cache_path(self) -> Path:
        """Return the private bare-repository path for this source."""

        root = self.cache_root or _default_cache_root()
        return _cache_path(self.source.url, root)

    @property
    def runtime_path(self) -> Path:
        """Return the stable extracted-runtime path for this exact source revision."""

        root = self.cache_root or _default_cache_root()
        return root / "runtimes" / self.cache_path.stem / self.source.commit.lower()

    @property
    def runtime_metadata_path(self) -> Path:
        return self.cache_path.with_suffix(".runtime.json")

    def materialize(
        self, destination: Path, clone_path: str | Path | None = None
    ) -> Path:
        """Materialize elements from an override or the managed cache."""

        if clone_path is not None:
            return self.materialize_clone(clone_path, destination)
        return self.materialize_cached(destination)

    def materialize_cached(self, destination: Path) -> Path:
        """Materialize core elements from the managed repository cache."""

        return self._use_managed_cache(
            lambda repository: self._archive_elements(
                repository, destination, managed_cache=True
            )
        )

    def materialize_runtime(
        self, destination: Path | None = None, clone_path: str | Path | None = None
    ) -> MaterializedRuntime:
        """Materialize only PrairieLearn's Python package and core elements."""

        if destination is None:
            return self._materialize_persistent_runtime(clone_path)
        if clone_path is not None:
            repository = Path(clone_path).resolve()
            self._validate_override(repository)
            return self._archive_runtime(repository, destination)

        def archive(repository: Path) -> MaterializedRuntime:
            runtime = self._archive_runtime(repository, destination, managed_cache=True)
            self._mark_runtime_ready(self.source.commit)
            return runtime

        return self._use_managed_cache(archive)

    def _use_managed_cache(self, operation: Callable[[Path], _Result]) -> _Result:
        repository = self.cache_path
        lock_path = repository.with_suffix(f"{repository.suffix}.lock")
        try:
            repository.parent.mkdir(parents=True, exist_ok=True)
            with self._lock_factory(lock_path, _CACHE_LOCK_TIMEOUT_SECONDS):
                self._ensure_cached_commit(repository)
                return operation(repository)
        except Timeout as exc:
            raise HarnessError(
                f"Timed out after {_CACHE_LOCK_TIMEOUT_SECONDS} seconds waiting for "
                f"managed PrairieLearn cache {repository}"
            ) from exc
        except OSError as exc:
            raise HarnessError(
                f"Unable to use managed PrairieLearn cache {repository} for revision "
                f"{self.source.commit} from {self.source.url}: {exc}. Supply "
                "--prairielearn-path to use another Git repository"
            ) from exc

    def _materialize_persistent_runtime(
        self, clone_path: str | Path | None
    ) -> MaterializedRuntime:
        destination = self.runtime_path
        lock_path = destination.with_name(f"{destination.name}.lock")
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with self._lock_factory(lock_path, _CACHE_LOCK_TIMEOUT_SECONDS):
                cached = self._runtime_at(destination)
                if cached is not None:
                    os.utime(destination)
                    self._prune_stale_runtimes(destination)
                    return cached
                with tempfile.TemporaryDirectory(
                    prefix=f".{destination.name}-", dir=destination.parent
                ) as temporary_directory:
                    temporary = Path(temporary_directory) / "runtime"
                    self.materialize_runtime(temporary, clone_path)
                    if destination.is_symlink() or destination.is_file():
                        destination.unlink()
                    elif destination.exists():
                        shutil.rmtree(destination)
                    temporary.rename(destination)
                runtime = self._runtime_at(destination)
                assert runtime is not None
                self._prune_stale_runtimes(destination)
                return runtime
        except Timeout as exc:
            raise HarnessError(
                f"Timed out after {_CACHE_LOCK_TIMEOUT_SECONDS} seconds waiting for "
                f"PrairieLearn runtime cache {destination}"
            ) from exc
        except OSError as exc:
            raise HarnessError(
                f"Unable to materialize PrairieLearn runtime cache {destination}: {exc}"
            ) from exc

    def _prune_stale_runtimes(self, current: Path) -> None:
        cutoff = time.time() - _RUNTIME_CACHE_MAX_AGE_SECONDS
        for candidate in current.parent.iterdir():
            try:
                should_prune = (
                    candidate != current
                    and not candidate.name.startswith(".")
                    and candidate.is_dir()
                    and candidate.stat().st_mtime < cutoff
                )
            except OSError:
                continue
            if not should_prune:
                continue
            lock_path = candidate.with_name(f"{candidate.name}.lock")
            try:
                with self._lock_factory(lock_path, 0):
                    shutil.rmtree(candidate)
            except (OSError, Timeout):
                continue

    @staticmethod
    def _runtime_at(destination: Path) -> MaterializedRuntime | None:
        python_path = destination / "python"
        elements_path = destination / "elements"
        if not (python_path / "pyproject.toml").is_file() or not elements_path.is_dir():
            return None
        return MaterializedRuntime(python_path=python_path, elements_path=elements_path)

    def materialize_clone(self, clone_path: str | Path, destination: Path) -> Path:
        """Materialize elements from an authoritative user-supplied repository."""

        repository = Path(clone_path).resolve()
        self._validate_override(repository)
        return self._archive_elements(repository, destination)

    def _validate_override(self, repository: Path) -> None:
        try:
            is_repository = self._git.is_repository(repository)
        except _GitError as exc:
            raise HarnessError(f"Unable to inspect {repository}: {exc}") from exc
        if not is_repository:
            raise HarnessError(
                f"{repository}: --prairielearn-path must name a Git repository"
            )
        try:
            has_commit = self._git.has_commit(repository, self.source.commit)
        except _GitError as exc:
            raise HarnessError(f"Unable to inspect {repository}: {exc}") from exc
        if not has_commit:
            raise HarnessError(
                f"{repository}: --prairielearn-path does not contain selected "
                f"PrairieLearn revision {self.source.commit}; the supplied repository "
                "is authoritative and will not be fetched"
            )

    def _validate_managed_cache(self, repository: Path) -> None:
        try:
            is_repository = self._git.is_repository(repository)
            is_bare = is_repository and self._git.is_bare_repository(repository)
            remote = self._git.origin_url(repository) if is_bare else None
        except _GitError as exc:
            raise HarnessError(
                f"Unable to inspect managed PrairieLearn cache {repository}: {exc}"
            ) from exc
        if not is_repository:
            raise HarnessError(
                f"Managed PrairieLearn cache {repository} is not a Git repository; "
                "remove it and retry"
            )
        if not is_bare:
            raise HarnessError(
                f"Managed PrairieLearn cache {repository} is not a bare Git "
                "repository; remove it and retry"
            )
        assert remote is not None
        if remote != self.source.url:
            raise HarnessError(
                f"Managed PrairieLearn cache {repository} has unexpected origin "
                f"{remote!r}; remove it and retry"
            )

    def _fetch_commit(
        self, repository: Path, *, cache_path: Path | None = None
    ) -> None:
        reported_path = cache_path or repository
        try:
            self._git.fetch_commit(repository, self.source.commit)
        except (_GitFetchError, _GitError) as exc:
            raise HarnessError(
                f"Unable to fetch PrairieLearn revision {self.source.commit} from "
                f"{self.source.url} into {reported_path}: {exc}. Supply "
                "--prairielearn-path with a Git repository containing revision "
                f"{self.source.commit} to run without this fetch"
            ) from exc

    def _initialize_cache(self, repository: Path) -> None:
        with tempfile.TemporaryDirectory(
            prefix=f".{repository.stem}-", dir=repository.parent
        ) as temporary_directory:
            temporary_repository = Path(temporary_directory) / "repository.git"
            try:
                self._git.initialize_bare(temporary_repository, self.source.url)
            except _GitError as exc:
                raise HarnessError(
                    f"Unable to initialize managed PrairieLearn cache "
                    f"{repository}: {exc}"
                ) from exc
            self._fetch_commit(temporary_repository, cache_path=repository)
            temporary_repository.rename(repository)

    def _ensure_cached_commit(self, repository: Path) -> None:
        if not repository.exists():
            self._initialize_cache(repository)
            return
        self._validate_managed_cache(repository)
        try:
            has_commit = self._git.has_commit(repository, self.source.commit)
        except _GitError as exc:
            raise HarnessError(
                f"Unable to inspect managed PrairieLearn cache {repository}: {exc}"
            ) from exc
        if not has_commit:
            self._fetch_commit(repository)

    def _archive_elements(
        self,
        repository: Path,
        destination: Path,
        *,
        managed_cache: bool = False,
    ) -> Path:
        archive = self._runtime_archive(
            repository, include_python=False, managed_cache=managed_cache
        )
        self._extract_archive(archive, destination)
        elements = destination / "elements"
        if not elements.is_dir():
            raise HarnessError(
                f"PrairieLearn revision {self.source.commit} contains no core elements"
            )
        return elements

    def _archive_runtime(
        self,
        repository: Path,
        destination: Path,
        *,
        managed_cache: bool = False,
    ) -> MaterializedRuntime:
        archive = self._runtime_archive(
            repository, include_python=True, managed_cache=managed_cache
        )
        self._extract_archive(archive, destination)
        elements = destination / "elements"
        python_path = destination / "python"
        if not elements.is_dir() or not (python_path / "pyproject.toml").is_file():
            raise HarnessError(
                f"PrairieLearn revision {self.source.commit} does not contain the "
                "required apps/prairielearn/python and elements directories"
            )
        return MaterializedRuntime(python_path=python_path, elements_path=elements)

    def _runtime_archive(
        self,
        repository: Path,
        *,
        include_python: bool,
        managed_cache: bool,
    ) -> bytes:
        kind = "runtime" if include_python else "elements"
        try:
            archive_method = (
                self._git.archive_runtime
                if include_python
                else self._git.archive_elements
            )
            return archive_method(
                repository,
                self.source.commit,
                allow_lazy_fetch=managed_cache,
            )
        except _GitError as exc:
            if not managed_cache:
                raise HarnessError(
                    f"Unable to archive PrairieLearn {kind} at revision "
                    f"{self.source.commit} from {repository}: {exc}"
                ) from exc
            raise HarnessError(
                f"Unable to archive PrairieLearn {kind} at revision "
                f"{self.source.commit} from {repository}: {exc}. The managed cache "
                f"uses {self.source.url}; supply --prairielearn-path with a Git "
                f"repository containing revision {self.source.commit} to bypass it"
            ) from exc

    @staticmethod
    def _extract_archive(archive: bytes, destination: Path) -> None:
        destination.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            tar.extractall(destination, filter="data")

    def cached_commits(self) -> tuple[str, ...]:
        """Return exact revisions retained by this source cache."""

        if not self.cache_path.exists():
            return ()
        try:
            self._validate_managed_cache(self.cache_path)
            return self._git.cached_commits(self.cache_path)
        except _GitError as exc:
            raise HarnessError(
                f"Unable to inspect managed PrairieLearn cache {self.cache_path}: {exc}"
            ) from exc

    def runtime_ready_commits(self) -> frozenset[str]:
        """Return cached revisions whose two runtime subtrees were hydrated."""

        return _runtime_ready_commits(self.runtime_metadata_path)

    def _mark_runtime_ready(self, commit: str) -> None:
        commits = sorted({*self.runtime_ready_commits(), commit.lower()})
        metadata = {"schema_version": 1, "commits": commits}
        temporary_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.runtime_metadata_path.parent,
                prefix=f".{self.runtime_metadata_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                json.dump(metadata, temporary, indent=2, sort_keys=True)
                temporary.write("\n")
            os.replace(temporary_name, self.runtime_metadata_path)
        finally:
            if temporary_name is not None:
                try:
                    Path(temporary_name).unlink()
                except FileNotFoundError:
                    pass


def discover_managed_caches(
    cache_root: Path | None = None,
) -> tuple[CachedPrairieLearnRepository, ...]:
    """Inspect every managed PrairieLearn source without contacting remotes."""

    root = cache_root or _default_cache_root()
    if not root.is_dir():
        return ()
    git = _SubprocessGitBackend()
    caches: list[CachedPrairieLearnRepository] = []
    for repository_path in sorted(root.glob("*.git")):
        try:
            if not git.is_repository(repository_path) or not git.is_bare_repository(
                repository_path
            ):
                raise HarnessError(
                    f"Managed PrairieLearn cache {repository_path} is not a bare "
                    "Git repository"
                )
            url = git.origin_url(repository_path)
            commits = git.cached_commits(repository_path)
        except _GitError as exc:
            raise HarnessError(
                f"Unable to inspect managed PrairieLearn cache {repository_path}: {exc}"
            ) from exc
        expected_path = _cache_path(url, root)
        if expected_path != repository_path:
            raise HarnessError(
                f"Managed PrairieLearn cache {repository_path} does not match its "
                f"origin {url!r}"
            )
        caches.append(
            CachedPrairieLearnRepository(
                url=url,
                path=repository_path,
                commits=commits,
                runtime_ready=_runtime_ready_commits(
                    repository_path.with_suffix(".runtime.json")
                ),
            )
        )
    return tuple(caches)
