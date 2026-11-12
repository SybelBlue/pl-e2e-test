"""Resolve and bootstrap one coherent PrairieLearn runtime revision."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .config import load_config
from .errors import HarnessError
from .repository import (
    PrairieLearnRepository,
    PrairieLearnSource,
    installed_prairielearn_source,
)

_RUNTIME_ROOT_ENV = "PL_E2E_RUNTIME_ROOT"
_RUNTIME_URL_ENV = "PL_E2E_RUNTIME_URL"
_RUNTIME_SELECTOR_ENV = "PL_E2E_RUNTIME_SELECTOR"
_RUNTIME_COMMIT_ENV = "PL_E2E_RUNTIME_COMMIT"
_FULL_COMMIT = re.compile(r"[0-9a-fA-F]{40}")
_FORWARDED_PATH_OPTIONS = frozenset(
    {
        "--config",
        "--course-root",
        "--junit-xml",
        "--junitxml",
        "--prairielearn-path",
        "--shard-report",
    }
)


@dataclass(frozen=True, slots=True)
class PrairieLearnIdentity:
    url: str
    selector: str
    commit: str

    def payload(self) -> dict[str, str]:
        return {
            "url": self.url,
            "selector": self.selector,
            "commit": self.commit,
        }


@dataclass(frozen=True, slots=True)
class RuntimeContext:
    identity: PrairieLearnIdentity
    root: Path

    @property
    def python_path(self) -> Path:
        return self.root / "python"

    @property
    def elements_path(self) -> Path:
        return self.root / "elements"


@dataclass(frozen=True, slots=True)
class RuntimeOptions:
    course_root: Path
    config_path: Path | None
    selector: str
    prairielearn_path: Path | None


def active_runtime() -> RuntimeContext | None:
    """Return the runtime inherited from the bootstrap process, if any."""

    root = os.environ.get(_RUNTIME_ROOT_ENV)
    if root is None:
        return None
    url = os.environ.get(_RUNTIME_URL_ENV)
    selector = os.environ.get(_RUNTIME_SELECTOR_ENV)
    commit = os.environ.get(_RUNTIME_COMMIT_ENV)
    if not url or not selector or not commit or _FULL_COMMIT.fullmatch(commit) is None:
        raise HarnessError("PrairieLearn runtime environment is incomplete")
    runtime_root = Path(root).resolve()
    context = RuntimeContext(
        PrairieLearnIdentity(url, selector, commit.lower()), runtime_root
    )
    if not (context.python_path / "pyproject.toml").is_file():
        raise HarnessError(
            f"PrairieLearn runtime Python package is missing from {context.python_path}"
        )
    if not context.elements_path.is_dir():
        raise HarnessError(
            f"PrairieLearn runtime elements are missing from {context.elements_path}"
        )
    return context


def _run_git(
    arguments: Sequence[str], *, cwd: Path | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    if cwd is not None and not cwd.is_dir():
        raise HarnessError(f"Git working directory does not exist: {cwd}")
    try:
        return subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            check=check,
            capture_output=True,
            text=True,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1"} if cwd else None,
        )
    except FileNotFoundError as exc:
        raise HarnessError("Required command not found: git") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or f"exit status {exc.returncode}"
        raise HarnessError(f"Git command failed: {detail}") from exc


def _remote_refs(url: str, patterns: Sequence[str]) -> dict[str, str]:
    result = _run_git(["ls-remote", url, *patterns])
    refs: dict[str, str] = {}
    for line in result.stdout.splitlines():
        try:
            commit, name = line.split("\t", 1)
        except ValueError as exc:
            raise HarnessError(f"Unexpected Git response from {url}: {line!r}") from exc
        if _FULL_COMMIT.fullmatch(commit) is None:
            raise HarnessError(f"Unexpected Git revision from {url}: {commit!r}")
        refs[name] = commit.lower()
    return refs


def resolve_remote_selector(url: str, selector: str) -> str:
    """Resolve a full commit, remote HEAD, branch, or tag to an exact commit."""

    if _FULL_COMMIT.fullmatch(selector):
        return selector.lower()
    if selector == "latest":
        refs = _remote_refs(url, ("HEAD",))
        try:
            return refs["HEAD"]
        except KeyError as exc:
            raise HarnessError(f"Unable to resolve remote HEAD for {url}") from exc

    branch_ref = f"refs/heads/{selector}"
    tag_ref = f"refs/tags/{selector}"
    peeled_tag_ref = f"{tag_ref}^{{}}"
    refs = _remote_refs(url, (branch_ref, tag_ref, peeled_tag_ref))
    branch = refs.get(branch_ref)
    tag = refs.get(peeled_tag_ref) or refs.get(tag_ref)
    if branch is not None and tag is not None:
        raise HarnessError(
            f"PrairieLearn selector {selector!r} is both a branch and a tag; "
            "use a full commit"
        )
    if branch is not None:
        return branch
    if tag is not None:
        return tag
    raise HarnessError(f"PrairieLearn selector {selector!r} was not found in {url}")


def _local_revision(repository: Path, revision: str) -> str | None:
    result = _run_git(
        ["rev-parse", "--verify", f"{revision}^{{commit}}"],
        cwd=repository,
        check=False,
    )
    if result.returncode != 0:
        return None
    commit = result.stdout.strip()
    if _FULL_COMMIT.fullmatch(commit) is None:
        raise HarnessError(f"Unexpected Git revision from {repository}: {commit!r}")
    return commit.lower()


def resolve_local_selector(repository: Path, selector: str) -> str:
    """Resolve a selector without fetching an authoritative local repository."""

    repository = repository.resolve()
    if _FULL_COMMIT.fullmatch(selector):
        commit = _local_revision(repository, selector)
        if commit is None:
            raise HarnessError(
                f"{repository} does not contain PrairieLearn revision {selector}"
            )
        return commit
    if selector == "latest":
        commit = _local_revision(repository, "HEAD")
        if commit is None:
            raise HarnessError(f"Unable to resolve HEAD in {repository}")
        return commit

    branch = _local_revision(repository, f"refs/heads/{selector}")
    tag = _local_revision(repository, f"refs/tags/{selector}")
    if branch is not None and tag is not None:
        raise HarnessError(
            f"PrairieLearn selector {selector!r} is both a branch and a tag in "
            f"{repository}; use a full commit"
        )
    if branch is not None:
        return branch
    if tag is not None:
        return tag
    raise HarnessError(
        f"PrairieLearn selector {selector!r} was not found in {repository}"
    )


def _local_source_url(repository: Path) -> str:
    result = _run_git(["remote", "get-url", "origin"], cwd=repository, check=False)
    return result.stdout.strip() if result.returncode == 0 else repository.as_uri()


def runtime_options(
    arguments: Sequence[str], *, course_root: str | Path | None = None
) -> RuntimeOptions:
    """Read runtime-related options without consuming ordinary pytest arguments."""

    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--course-root", type=Path)
    parser.add_argument("--config", dest="config_path", type=Path)
    parser.add_argument("--prairielearn-version")
    parser.add_argument("--prairielearn-path", type=Path)
    parsed, _ = parser.parse_known_args(arguments)
    root = Path(parsed.course_root or course_root or Path.cwd()).resolve()
    config = load_config(parsed.config_path, course_root=root)
    selector = parsed.prairielearn_version or config.prairielearn_version
    return RuntimeOptions(
        course_root=root,
        config_path=parsed.config_path,
        selector=selector,
        prairielearn_path=(
            parsed.prairielearn_path.resolve()
            if parsed.prairielearn_path is not None
            else None
        ),
    )


def resolve_identity(options: RuntimeOptions) -> PrairieLearnIdentity:
    """Resolve configured source and selector to one exact PrairieLearn commit."""

    if options.prairielearn_path is not None:
        url = _local_source_url(options.prairielearn_path)
        commit = resolve_local_selector(options.prairielearn_path, options.selector)
    else:
        installed = installed_prairielearn_source(options.course_root)
        url = installed.url
        commit = resolve_remote_selector(url, options.selector)
    return PrairieLearnIdentity(url=url, selector=options.selector, commit=commit)


def _uv_project_root(course_root: Path) -> Path:
    candidates = (course_root, Path.cwd().resolve())
    for candidate in candidates:
        for directory in (candidate, *candidate.parents):
            if (directory / "pyproject.toml").is_file() and (
                directory / "uv.lock"
            ).is_file():
                return directory
    raise HarnessError(
        "Could not find the uv project needed to launch the selected "
        "PrairieLearn runtime"
    )


def _absolute_forwarded_paths(
    arguments: Sequence[str], *, base: Path | None = None
) -> list[str]:
    """Make path options independent of the bootstrap child's working directory."""

    root = (base or Path.cwd()).resolve()
    absolute: list[str] = []
    path_value = False
    for argument in arguments:
        if path_value:
            path = Path(argument)
            absolute.append(os.fspath(path if path.is_absolute() else root / path))
            path_value = False
            continue
        option, separator, value = argument.partition("=")
        if option not in _FORWARDED_PATH_OPTIONS:
            absolute.append(argument)
            continue
        if not separator:
            absolute.append(argument)
            path_value = True
            continue
        path = Path(value)
        resolved = path if path.is_absolute() else root / path
        absolute.append(f"{option}={resolved}")
    return absolute


def bootstrap_command(
    command: Sequence[str],
    *,
    arguments: Sequence[str],
    course_root: str | Path | None = None,
) -> int | None:
    """Run *command* in the selected uv overlay, or return None when active."""

    if active_runtime() is not None:
        return None
    caller_cwd = Path.cwd().resolve()
    options = runtime_options(arguments, course_root=course_root)
    identity = resolve_identity(options)
    source = PrairieLearnSource(identity.url, identity.commit)
    uv = shutil.which("uv")
    if uv is None:
        raise HarnessError("Required command not found: uv")

    with tempfile.TemporaryDirectory(prefix="pl-e2e-runtime-") as temporary:
        runtime = PrairieLearnRepository(source).materialize_runtime(
            Path(temporary), options.prairielearn_path
        )
        environment = {
            **os.environ,
            _RUNTIME_ROOT_ENV: str(Path(temporary).resolve()),
            _RUNTIME_URL_ENV: identity.url,
            _RUNTIME_SELECTOR_ENV: identity.selector,
            _RUNTIME_COMMIT_ENV: identity.commit,
        }
        project_root = _uv_project_root(options.course_root)
        try:
            result = subprocess.run(
                [
                    uv,
                    "run",
                    "--project",
                    str(project_root),
                    "--frozen",
                    "--with",
                    str(runtime.python_path),
                    "python",
                    "-m",
                    "prairielearn_e2e",
                    *_absolute_forwarded_paths(command, base=caller_cwd),
                ],
                cwd=options.course_root,
                env=environment,
                check=False,
            )
        except KeyboardInterrupt:
            return 130
        except OSError as exc:
            raise HarnessError(f"Unable to launch PrairieLearn runtime: {exc}") from exc
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def current_identity(course_root: str | Path | None = None) -> PrairieLearnIdentity:
    """Return report identity for an active or directly installed runtime."""

    runtime = active_runtime()
    if runtime is not None:
        return runtime.identity
    source = installed_prairielearn_source(Path(course_root or Path.cwd()).resolve())
    return PrairieLearnIdentity(source.url, source.commit, source.commit)
