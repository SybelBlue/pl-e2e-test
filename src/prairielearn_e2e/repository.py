"""Resolve and materialize the PrairieLearn source used by the harness."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tempfile
import tomllib
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from importlib.metadata import distribution
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from filelock import FileLock, Timeout
from platformdirs import user_cache_path

from ._git import _GitBackend, _GitError, _GitFetchError, _SubprocessGitBackend
from .errors import HarnessError

_CACHE_LOCK_TIMEOUT_SECONDS = 120
_UV_GIT_QUERY_PARAMETERS = frozenset({"branch", "rev", "subdirectory", "tag"})
_LockFactory = Callable[[Path, float], AbstractContextManager[object]]


@dataclass(frozen=True)
class PrairieLearnSource:
    """The exact Git source installed in the current Python environment."""

    url: str
    commit: str


def _valid_source(url: object, commit: object) -> PrairieLearnSource | None:
    if not isinstance(url, str) or not url:
        return None
    if not isinstance(commit, str) or not commit:
        return None
    if any(character not in "0123456789abcdefABCDEF" for character in commit):
        return None
    return PrairieLearnSource(url=url, commit=commit)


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


def prairielearn_cache_path(
    source: PrairieLearnSource, *, cache_root: Path | None = None
) -> Path:
    """Return the private bare-repository path for *source*."""

    source_key = hashlib.sha256(source.url.encode()).hexdigest()
    root = cache_root or (
        user_cache_path("pl-e2e-test", appauthor=False) / "prairielearn"
    )
    return root / f"{source_key}.git"


def _file_lock(path: Path, timeout: float) -> AbstractContextManager[object]:
    return FileLock(path, timeout=timeout)


def _validate_managed_cache(
    repository: Path, source: PrairieLearnSource, git: _GitBackend
) -> None:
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
    if remote != source.url:
        raise HarnessError(
            f"Managed PrairieLearn cache {repository} has unexpected origin {remote!r}; "
            "remove it and retry"
        )


def _fetch_commit(
    repository: Path,
    source: PrairieLearnSource,
    git: _GitBackend,
    *,
    cache_path: Path | None = None,
) -> None:
    reported_path = cache_path or repository
    try:
        git.fetch_commit(repository, source.commit)
    except (_GitFetchError, _GitError) as exc:
        raise HarnessError(
            f"Unable to fetch PrairieLearn revision {source.commit} from {source.url} "
            f"into {reported_path}: {exc}. Supply --prairielearn-path with a Git "
            "repository containing "
            f"revision {source.commit} to run without this fetch"
        ) from exc


def _initialize_cache(
    repository: Path, source: PrairieLearnSource, git: _GitBackend
) -> None:
    with tempfile.TemporaryDirectory(
        prefix=f".{repository.stem}-", dir=repository.parent
    ) as temporary_directory:
        temporary_repository = Path(temporary_directory) / "repository.git"
        try:
            git.initialize_bare(temporary_repository, source.url)
        except _GitError as exc:
            raise HarnessError(
                f"Unable to initialize managed PrairieLearn cache {repository}: {exc}"
            ) from exc
        _fetch_commit(temporary_repository, source, git, cache_path=repository)
        temporary_repository.rename(repository)


def _ensure_cached_commit(
    repository: Path, source: PrairieLearnSource, git: _GitBackend
) -> None:
    if not repository.exists():
        _initialize_cache(repository, source, git)
        return
    _validate_managed_cache(repository, source, git)
    try:
        has_commit = git.has_commit(repository, source.commit)
    except _GitError as exc:
        raise HarnessError(
            f"Unable to inspect managed PrairieLearn cache {repository}: {exc}"
        ) from exc
    if not has_commit:
        _fetch_commit(repository, source, git)


def _archive_elements(
    repository: Path,
    source: PrairieLearnSource,
    destination: Path,
    git: _GitBackend,
    *,
    managed_cache: bool = False,
) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    try:
        archive = git.archive_elements(repository, source.commit)
    except _GitError as exc:
        if not managed_cache:
            raise HarnessError(
                f"Unable to archive PrairieLearn elements at revision "
                f"{source.commit} from {repository}: {exc}"
            ) from exc
        raise HarnessError(
            f"Unable to archive PrairieLearn elements at revision {source.commit} "
            f"from {repository}: {exc}. The managed cache uses {source.url}; supply "
            "--prairielearn-path "
            f"with a Git repository containing revision {source.commit} to bypass it"
        ) from exc
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        tar.extractall(destination, filter="data")
    elements = destination / "elements"
    if not elements.is_dir():
        raise HarnessError(
            f"PrairieLearn revision {source.commit} contains no core elements"
        )
    return elements


def materialize_cached_elements(
    source: PrairieLearnSource,
    destination: Path,
    *,
    _git: _GitBackend | None = None,
    _cache_root: Path | None = None,
    _lock_factory: _LockFactory | None = None,
) -> Path:
    """Materialize core elements from the managed repository cache."""

    git = _git or _SubprocessGitBackend()
    lock_factory = _lock_factory or _file_lock
    repository = prairielearn_cache_path(source, cache_root=_cache_root)
    lock_path = repository.with_suffix(f"{repository.suffix}.lock")
    try:
        repository.parent.mkdir(parents=True, exist_ok=True)
        with lock_factory(lock_path, _CACHE_LOCK_TIMEOUT_SECONDS):
            _ensure_cached_commit(repository, source, git)
            return _archive_elements(
                repository, source, destination, git, managed_cache=True
            )
    except Timeout as exc:
        raise HarnessError(
            f"Timed out after {_CACHE_LOCK_TIMEOUT_SECONDS} seconds waiting for "
            f"managed PrairieLearn cache {repository}"
        ) from exc
    except OSError as exc:
        raise HarnessError(
            f"Unable to use managed PrairieLearn cache {repository} for revision "
            f"{source.commit} from {source.url}: {exc}. Supply --prairielearn-path "
            "to use another Git repository"
        ) from exc


def materialize_clone_elements(
    clone_path: str | Path,
    source: PrairieLearnSource,
    destination: Path,
    *,
    _git: _GitBackend | None = None,
) -> Path:
    """Materialize core elements from an authoritative user-supplied repository."""

    repository = Path(clone_path).resolve()
    git = _git or _SubprocessGitBackend()
    try:
        is_repository = git.is_repository(repository)
    except _GitError as exc:
        raise HarnessError(f"Unable to inspect {repository}: {exc}") from exc
    if not is_repository:
        raise HarnessError(
            f"{repository}: --prairielearn-path must name a Git repository"
        )
    try:
        has_commit = git.has_commit(repository, source.commit)
    except _GitError as exc:
        raise HarnessError(f"Unable to inspect {repository}: {exc}") from exc
    if not has_commit:
        raise HarnessError(
            f"{repository}: --prairielearn-path does not contain installed "
            f"PrairieLearn revision {source.commit}; the supplied repository is "
            "authoritative and will not be fetched"
        )
    return _archive_elements(repository, source, destination, git)
