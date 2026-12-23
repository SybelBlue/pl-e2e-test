"""Resolve and materialize the PrairieLearn source used by the harness."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
import tomllib
import warnings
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
_CACHE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
_CACHE_KEY = re.compile(r"[0-9a-f]{64}")
_RUNTIME_SOURCE_FILENAME = ".source.json"
_QUESTION_SCHEMA_RELATIVE_PATH = Path("src/schemas/schemas/infoQuestion.json")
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


def clear_managed_cache(cache_root: Path | None = None) -> Path:
    """Remove every managed PrairieLearn repository and hydrated runtime."""

    root = cache_root or _default_cache_root()
    try:
        shutil.rmtree(root)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise HarnessError(f"Unable to clear PrairieLearn cache {root}: {exc}") from exc
    return root


def _runtime_ready_commits(path: Path) -> frozenset[str]:
    if not path.is_dir():
        return frozenset()
    return frozenset(
        candidate.name.lower()
        for candidate in path.iterdir()
        if _FULL_COMMIT.fullmatch(candidate.name) is not None
        and (candidate / "python/pyproject.toml").is_file()
        and (candidate / "elements").is_dir()
    )


def _runtime_source_url(path: Path) -> str | None:
    try:
        payload = json.loads((path / _RUNTIME_SOURCE_FILENAME).read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError):
        return None
    url = payload.get("url") if isinstance(payload, dict) else None
    return url if isinstance(url, str) and url else None


def _managed_cache_url(
    repository: Path,
    git: _GitBackend,
    *,
    expected_url: str | None = None,
) -> str:
    try:
        is_repository = git.is_repository(repository)
        is_bare = is_repository and git.is_bare_repository(repository)
        remote = git.origin_url(repository) if is_bare else None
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
            f"Managed PrairieLearn cache {repository} is not a bare Git repository; "
            "remove it and retry"
        )
    assert remote is not None
    if expected_url is not None and remote != expected_url:
        raise HarnessError(
            f"Managed PrairieLearn cache {repository} has unexpected origin "
            f"{remote!r}; remove it and retry"
        )
    return remote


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
            return self._archive_runtime(repository, destination, managed_cache=True)

        return self._use_managed_cache(archive)

    def materialize_question_schema(
        self,
        clone_path: str | Path | None = None,
        *,
        runtime_root: Path | None = None,
    ) -> Path:
        """Cache the selected revision's question schema without rehydrating runtime."""

        root = runtime_root or self.runtime_path
        destination = root / _QUESTION_SCHEMA_RELATIVE_PATH
        if destination.is_file():
            return destination
        lock_path = root.with_name(f"{root.name}.question-schema.lock")
        try:
            root.parent.mkdir(parents=True, exist_ok=True)
            with self._lock_factory(lock_path, _CACHE_LOCK_TIMEOUT_SECONDS):
                if destination.is_file():
                    return destination
                if clone_path is not None:
                    source_repository = Path(clone_path).resolve()
                    self._validate_override(source_repository)
                    schema = self._git.read_question_schema(
                        source_repository, self.source.commit
                    )
                else:
                    schema = self._use_managed_cache(
                        lambda source_repository: self._git.read_question_schema(
                            source_repository, self.source.commit
                        )
                    )
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary_path: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        dir=destination.parent,
                        prefix=f".{destination.name}.",
                        suffix=".tmp",
                        delete=False,
                    ) as temporary:
                        temporary.write(schema)
                        temporary_path = Path(temporary.name)
                    temporary_path.chmod(0o644)
                    os.replace(temporary_path, destination)
                finally:
                    if temporary_path is not None:
                        temporary_path.unlink(missing_ok=True)
                return destination
        except Timeout as exc:
            raise HarnessError(
                f"Timed out waiting for PrairieLearn question schema cache "
                f"{destination}"
            ) from exc
        except _GitError as exc:
            raise HarnessError(
                f"Unable to read infoQuestion.json from selected PrairieLearn "
                f"revision {self.source.commit}: {exc}"
            ) from exc
        except OSError as exc:
            raise HarnessError(
                f"Unable to cache selected PrairieLearn question schema "
                f"at {destination}: {exc}"
            ) from exc

    def _use_managed_cache(self, operation: Callable[[Path], _Result]) -> _Result:
        repository = self.cache_path
        lock_path = repository.with_suffix(f"{repository.suffix}.lock")
        try:
            repository.parent.mkdir(parents=True, exist_ok=True)
            with self._lock_factory(lock_path, _CACHE_LOCK_TIMEOUT_SECONDS):
                self._ensure_cached_commit(repository)
                result = operation(repository)
                self._maintain_repository_cache(repository)
                return result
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
                    self._maintain_runtime_cache(destination)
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
                self._maintain_runtime_cache(destination)
                return runtime
        except Timeout as exc:
            raise HarnessError(
                f"Timed out after {_CACHE_LOCK_TIMEOUT_SECONDS} seconds waiting for "
                f"PrairieLearn runtime cache {destination}"
            ) from exc
        except OSError as exc:
            cached = self._runtime_at(destination)
            if cached is not None:
                self._maintain_runtime_cache(destination)
                return cached
            raise HarnessError(
                f"Unable to materialize PrairieLearn runtime cache {destination}: {exc}"
            ) from exc

    def _maintain_runtime_cache(self, current: Path) -> None:
        """Best-effort recency, inventory, and pruning bookkeeping."""

        for operation in (
            lambda: os.utime(current),
            lambda: self._record_runtime_source(current.parent),
            lambda: self._prune_stale_runtimes(current),
            lambda: self._prune_stale_repositories(None),
        ):
            try:
                operation()
            except OSError:
                pass

    def _maintain_repository_cache(self, current: Path) -> None:
        """Best-effort recency and pruning bookkeeping for bare repositories."""

        for operation in (
            lambda: os.utime(current),
            lambda: self._prune_stale_repositories(current),
            lambda: self._prune_stale_runtimes(None),
        ):
            try:
                operation()
            except OSError:
                pass

    def _record_runtime_source(self, runtime_root: Path) -> None:
        source_path = runtime_root / _RUNTIME_SOURCE_FILENAME
        if source_path.is_file():
            return
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=runtime_root,
            prefix=f".{_RUNTIME_SOURCE_FILENAME}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump({"url": self.source.url}, temporary, sort_keys=True)
            temporary.write("\n")
        try:
            os.replace(temporary_path, source_path)
        finally:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass

    def _prune_stale_repositories(self, current: Path | None) -> None:
        root = self.cache_root or _default_cache_root()
        cutoff = time.time() - _CACHE_MAX_AGE_SECONDS
        for candidate in root.glob("*.git"):
            try:
                should_prune = (
                    candidate != current
                    and _CACHE_KEY.fullmatch(candidate.stem) is not None
                    and not candidate.is_symlink()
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

    def _prune_stale_runtimes(self, current: Path | None) -> None:
        root = self.cache_root or _default_cache_root()
        runtimes_root = root / "runtimes"
        if not runtimes_root.is_dir():
            return
        cutoff = time.time() - _CACHE_MAX_AGE_SECONDS
        for runtime_root in runtimes_root.iterdir():
            if (
                _CACHE_KEY.fullmatch(runtime_root.name) is None
                or runtime_root.is_symlink()
                or not runtime_root.is_dir()
            ):
                continue
            for candidate in runtime_root.iterdir():
                try:
                    should_prune = (
                        candidate != current
                        and _FULL_COMMIT.fullmatch(candidate.name) is not None
                        and not candidate.is_symlink()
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
                f"PrairieLearn revision {self.source.commit}; fetch that revision into "
                "the supplied repository and retry"
            )

    def _validate_managed_cache(self, repository: Path) -> None:
        _managed_cache_url(repository, self._git, expected_url=self.source.url)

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
            cached_commits = self._git.cached_commits(repository)
        except _GitError as exc:
            raise HarnessError(
                f"Unable to inspect managed PrairieLearn cache {repository}: {exc}"
            ) from exc
        if self.source.commit not in cached_commits:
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
        runtime = self._runtime_at(destination)
        if runtime is None:
            raise HarnessError(
                f"PrairieLearn revision {self.source.commit} does not contain the "
                "required apps/prairielearn/python and elements directories"
            )
        return runtime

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
            return archive_method(repository, self.source.commit)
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


def discover_managed_caches(
    cache_root: Path | None = None,
) -> tuple[CachedPrairieLearnRepository, ...]:
    """Inspect every managed PrairieLearn source without contacting remotes."""

    root = cache_root or _default_cache_root()
    if not root.is_dir():
        return ()
    git = _SubprocessGitBackend()
    caches: dict[str, CachedPrairieLearnRepository] = {}
    for repository_path in sorted(root.glob("*.git")):
        try:
            url = _managed_cache_url(repository_path, git)
            commits = git.cached_commits(repository_path)
            if _cache_path(url, root) != repository_path:
                raise HarnessError(
                    f"Managed PrairieLearn cache {repository_path} does not match "
                    f"its origin {url!r}"
                )
        except (HarnessError, _GitError) as exc:
            warnings.warn(
                f"Skipping invalid PrairieLearn cache {repository_path}: {exc}",
                RuntimeWarning,
                stacklevel=2,
            )
            continue
        caches[repository_path.stem] = CachedPrairieLearnRepository(
            url=url,
            path=repository_path,
            commits=commits,
            runtime_ready=frozenset(),
        )

    runtimes_root = root / "runtimes"
    if runtimes_root.is_dir():
        for runtime_root in sorted(runtimes_root.iterdir()):
            if not runtime_root.is_dir():
                continue
            cached = caches.get(runtime_root.name)
            url = (
                cached.url if cached is not None else _runtime_source_url(runtime_root)
            )
            if url is None:
                continue
            expected_path = _cache_path(url, root)
            if expected_path.stem != runtime_root.name:
                warnings.warn(
                    f"Skipping PrairieLearn runtime cache {runtime_root}: source "
                    f"metadata does not match {url!r}",
                    RuntimeWarning,
                    stacklevel=2,
                )
                continue
            caches[runtime_root.name] = CachedPrairieLearnRepository(
                url=url,
                path=cached.path if cached is not None else expected_path,
                commits=cached.commits if cached is not None else (),
                runtime_ready=_runtime_ready_commits(runtime_root),
            )
    return tuple(caches[key] for key in sorted(caches))
