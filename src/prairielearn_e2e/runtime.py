"""Resolve and bootstrap one coherent PrairieLearn runtime revision."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ._git import _FULL_COMMIT, _GitError, _run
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
_RUNTIME_SOURCE_PATH_ENV = "PL_E2E_RUNTIME_SOURCE_PATH"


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
    source_path: Path | None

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
    source_path = os.environ.get(_RUNTIME_SOURCE_PATH_ENV)
    context = RuntimeContext(
        PrairieLearnIdentity(url, selector, commit.lower()),
        runtime_root,
        Path(source_path).resolve() if source_path else None,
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
        result = _run(
            ["git", *arguments],
            check=check,
            stdout=subprocess.PIPE,
            cwd=cwd,
        )
    except _GitError as exc:
        raise HarnessError(str(exc)) from exc
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode(errors="replace"),
        result.stderr.decode(errors="replace"),
    )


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


def resolve_remote_tag(url: str, tag: str) -> str:
    """Resolve one exact remote tag without accepting a same-named branch."""

    tag_ref = f"refs/tags/{tag}"
    peeled_tag_ref = f"{tag_ref}^{{}}"
    refs = _remote_refs(url, (tag_ref, peeled_tag_ref))
    commit = refs.get(peeled_tag_ref) or refs.get(tag_ref)
    if commit is None:
        raise HarnessError(f"PrairieLearn tag {tag!r} was not found in {url}")
    return commit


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


def resolve_local_tag(repository: Path, tag: str) -> str:
    """Resolve one exact tag in an authoritative local repository."""

    repository = repository.resolve()
    commit = _local_revision(repository, f"refs/tags/{tag}")
    if commit is None:
        raise HarnessError(f"PrairieLearn tag {tag!r} was not found in {repository}")
    return commit


def _local_source_url(repository: Path) -> str:
    result = _run_git(["remote", "get-url", "origin"], cwd=repository, check=False)
    return result.stdout.strip() if result.returncode == 0 else repository.as_uri()


def runtime_options(
    arguments: Sequence[str], *, course_root: str | Path | None = None
) -> RuntimeOptions:
    """Read runtime-related options without consuming ordinary pytest arguments."""

    values: dict[str, str] = {}
    names = {
        "--course-root": "course_root",
        "--config": "config_path",
        "--prairielearn-version": "prairielearn_version",
        "--prairielearn-path": "prairielearn_path",
    }
    index = 0
    while index < len(arguments):
        token = arguments[index]
        option, separator, inline = token.partition("=")
        destination = names.get(option)
        if destination is None:
            index += 1
            continue
        if separator:
            value = inline
        else:
            index += 1
            if index >= len(arguments):
                raise ValueError(f"argument {option}: expected one argument")
            value = arguments[index]
        values[destination] = value
        index += 1

    selected_root = values.get("course_root")
    config_value = values.get("config_path")
    path_value = values.get("prairielearn_path")
    root = Path(selected_root or course_root or Path.cwd()).resolve()
    config_path = Path(config_value) if config_value is not None else None
    config = load_config(config_path, course_root=root)
    selector = values.get("prairielearn_version") or config.prairielearn_version
    return RuntimeOptions(
        course_root=root,
        config_path=config_path,
        selector=selector,
        prairielearn_path=(
            Path(path_value).resolve() if path_value is not None else None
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


def runtime_matches_selector(runtime: RuntimeContext, selector: str) -> bool:
    """Return whether *selector* denotes the already-active runtime."""

    return selector == runtime.identity.selector or (
        _FULL_COMMIT.fullmatch(selector) is not None
        and selector.lower() == runtime.identity.commit
    )


def pin_prairielearn_version(arguments: Sequence[str], commit: str) -> list[str]:
    """Replace any PrairieLearn selector with one exact replay revision."""

    pinned: list[str] = []
    skip_value = False
    for argument in arguments:
        if skip_value:
            skip_value = False
            continue
        if argument == "--prairielearn-version":
            skip_value = True
            continue
        if argument.startswith("--prairielearn-version="):
            continue
        pinned.append(argument)
    pinned.extend(("--prairielearn-version", commit))
    return pinned


def validate_active_runtime(runtime: RuntimeContext, options: RuntimeOptions) -> None:
    """Reject options that request a different runtime than the inherited one."""

    if options.prairielearn_path is not None:
        matches = (
            runtime.source_path == options.prairielearn_path
            and runtime_matches_selector(runtime, options.selector)
        )
    else:
        matches = runtime_matches_selector(runtime, options.selector)
    if not matches:
        raise HarnessError(
            "Active PrairieLearn runtime "
            f"{runtime.identity.selector!r}@{runtime.identity.commit} does not match "
            f"requested selector {options.selector!r}"
        )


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


def bootstrap_command(
    command: Sequence[str],
    *,
    arguments: Sequence[str],
    course_root: str | Path | None = None,
    extra_environment: Mapping[str, str] | None = None,
) -> int | None:
    """Run *command* in the selected uv overlay, or return None when active."""

    options = runtime_options(arguments, course_root=course_root)
    inherited = active_runtime()
    if inherited is not None:
        validate_active_runtime(inherited, options)
        return None
    caller_cwd = Path.cwd().resolve()
    uv = shutil.which("uv")
    if uv is None:
        raise HarnessError("Required command not found: uv")
    project_root = _uv_project_root(options.course_root)

    identity = resolve_identity(options)
    source = PrairieLearnSource(identity.url, identity.commit)
    runtime = PrairieLearnRepository(source).materialize_runtime(
        clone_path=options.prairielearn_path
    )
    environment = {
        **os.environ,
        **(extra_environment or {}),
        _RUNTIME_ROOT_ENV: str(runtime.python_path.parent.resolve()),
        _RUNTIME_URL_ENV: identity.url,
        _RUNTIME_SELECTOR_ENV: identity.selector,
        _RUNTIME_COMMIT_ENV: identity.commit,
    }
    if options.prairielearn_path is not None:
        environment[_RUNTIME_SOURCE_PATH_ENV] = os.fspath(options.prairielearn_path)
    else:
        environment.pop(_RUNTIME_SOURCE_PATH_ENV, None)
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
                *command,
            ],
            cwd=caller_cwd,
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
