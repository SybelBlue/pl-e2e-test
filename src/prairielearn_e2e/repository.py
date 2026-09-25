"""Resolve and materialize the PrairieLearn source used by the harness."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass
from importlib.metadata import distribution
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from filelock import FileLock, Timeout
from platformdirs import user_cache_path

from .errors import HarnessError

_CACHE_LOCK_TIMEOUT_SECONDS = 120
_CACHE_REF_PREFIX = "refs/prairielearn-e2e/commits"
_UV_GIT_QUERY_PARAMETERS = frozenset({"branch", "rev", "subdirectory", "tag"})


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


def prairielearn_cache_path(source: PrairieLearnSource) -> Path:
    """Return the private bare-repository path for *source*."""

    source_key = hashlib.sha256(source.url.encode()).hexdigest()
    return (
        user_cache_path("pl-e2e-test", appauthor=False)
        / "prairielearn"
        / f"{source_key}.git"
    )


def _run(
    arguments: list[str],
    *,
    stdout: int | None = None,
    operation: str,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            arguments,
            check=True,
            stdout=stdout,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = ""
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            detail = f": {exc.stderr.decode(errors='replace').strip()}"
        raise HarnessError(f"{operation}{detail}") from exc


def _run_git(
    repository: Path,
    *arguments: str,
    stdout: int | None = None,
    operation: str,
) -> subprocess.CompletedProcess[bytes]:
    return _run(
        ["git", "-C", str(repository), *arguments],
        stdout=stdout,
        operation=operation,
    )


def _is_git_repository(repository: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "--git-dir"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise HarnessError(f"Unable to run Git: {exc}") from exc
    return result.returncode == 0


def _has_commit(repository: Path, commit: str) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "cat-file", "-e", f"{commit}^{{commit}}"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise HarnessError(f"Unable to run Git: {exc}") from exc
    return result.returncode == 0


def _validate_managed_cache(repository: Path, source: PrairieLearnSource) -> None:
    if not _is_git_repository(repository):
        raise HarnessError(
            f"Managed PrairieLearn cache {repository} is not a Git repository; "
            "remove it and retry"
        )
    bare = _run_git(
        repository,
        "rev-parse",
        "--is-bare-repository",
        stdout=subprocess.PIPE,
        operation=f"Unable to inspect managed PrairieLearn cache {repository}",
    ).stdout
    if bare.strip() != b"true":
        raise HarnessError(
            f"Managed PrairieLearn cache {repository} is not a bare Git repository; "
            "remove it and retry"
        )
    remote = (
        _run_git(
            repository,
            "remote",
            "get-url",
            "origin",
            stdout=subprocess.PIPE,
            operation=f"Unable to inspect managed PrairieLearn cache {repository}",
        )
        .stdout.decode(errors="replace")
        .strip()
    )
    if remote != source.url:
        raise HarnessError(
            f"Managed PrairieLearn cache {repository} has unexpected origin {remote!r}; "
            "remove it and retry"
        )


def _fetch_commit(
    repository: Path,
    source: PrairieLearnSource,
    *,
    cache_path: Path | None = None,
) -> None:
    reference = f"{_CACHE_REF_PREFIX}/{source.commit}"
    reported_path = cache_path or repository
    try:
        _run_git(
            repository,
            "fetch",
            "--no-tags",
            "--depth=1",
            "--filter=blob:none",
            "origin",
            f"{source.commit}:{reference}",
            operation=(
                f"Unable to fetch PrairieLearn revision {source.commit} "
                f"from {source.url} into {reported_path}"
            ),
        )
    except HarnessError as exc:
        raise HarnessError(
            f"{exc}. Supply --prairielearn-path with a Git repository containing "
            f"revision {source.commit} to run without this fetch"
        ) from exc


def _initialize_cache(repository: Path, source: PrairieLearnSource) -> None:
    with tempfile.TemporaryDirectory(
        prefix=f".{repository.stem}-", dir=repository.parent
    ) as temporary_directory:
        temporary_repository = Path(temporary_directory) / "repository.git"
        _run(
            ["git", "init", "--bare", str(temporary_repository)],
            stdout=subprocess.DEVNULL,
            operation=f"Unable to initialize managed PrairieLearn cache {repository}",
        )
        _run_git(
            temporary_repository,
            "remote",
            "add",
            "origin",
            source.url,
            operation=f"Unable to configure managed PrairieLearn cache {repository}",
        )
        _run_git(
            temporary_repository,
            "config",
            "remote.origin.promisor",
            "true",
            operation=f"Unable to configure managed PrairieLearn cache {repository}",
        )
        _run_git(
            temporary_repository,
            "config",
            "remote.origin.partialclonefilter",
            "blob:none",
            operation=f"Unable to configure managed PrairieLearn cache {repository}",
        )
        _fetch_commit(temporary_repository, source, cache_path=repository)
        temporary_repository.rename(repository)


def _ensure_cached_commit(repository: Path, source: PrairieLearnSource) -> None:
    if not repository.exists():
        _initialize_cache(repository, source)
        return
    _validate_managed_cache(repository, source)
    if not _has_commit(repository, source.commit):
        _fetch_commit(repository, source)


def _archive_elements(
    repository: Path,
    source: PrairieLearnSource,
    destination: Path,
    *,
    managed_cache: bool = False,
) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    try:
        archive = _run_git(
            repository,
            "archive",
            "--format=tar",
            f"{source.commit}:apps/prairielearn",
            "elements",
            stdout=subprocess.PIPE,
            operation=(
                f"Unable to archive PrairieLearn elements at revision {source.commit} "
                f"from {repository}"
            ),
        ).stdout
    except HarnessError as exc:
        if not managed_cache:
            raise
        raise HarnessError(
            f"{exc}. The managed cache uses {source.url}; supply --prairielearn-path "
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


def materialize_cached_elements(source: PrairieLearnSource, destination: Path) -> Path:
    """Materialize core elements from the managed repository cache."""

    repository = prairielearn_cache_path(source)
    lock_path = repository.with_suffix(f"{repository.suffix}.lock")
    try:
        repository.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(lock_path, timeout=_CACHE_LOCK_TIMEOUT_SECONDS):
            _ensure_cached_commit(repository, source)
            return _archive_elements(
                repository, source, destination, managed_cache=True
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
) -> Path:
    """Materialize core elements from an authoritative user-supplied repository."""

    repository = Path(clone_path).resolve()
    if not _is_git_repository(repository):
        raise HarnessError(
            f"{repository}: --prairielearn-path must name a Git repository"
        )
    if not _has_commit(repository, source.commit):
        raise HarnessError(
            f"{repository}: --prairielearn-path does not contain installed "
            f"PrairieLearn revision {source.commit}; the supplied repository is "
            "authoritative and will not be fetched"
        )
    return _archive_elements(repository, source, destination)
