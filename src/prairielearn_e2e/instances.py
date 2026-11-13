"""Show PrairieLearn revisions available to pl-e2e-test."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from rich.console import Console
from rich.table import Table

from ._git import _FULL_COMMIT
from .config import load_config, set_prairielearn_version
from .errors import HarnessError
from .repository import (
    PrairieLearnRepository,
    PrairieLearnSource,
    discover_managed_caches,
    installed_prairielearn_source,
)
from .runtime import (
    _local_source_url,
    active_runtime,
    resolve_local_selector,
    resolve_local_tag,
    resolve_remote_selector,
    resolve_remote_tag,
)

_PRAIRIELEARN_RELEASE_TAG = re.compile(r"v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)*")


def _display_commit(commit: str | None) -> str:
    return commit if commit else "—"


def _set_configured_version(
    value: str,
    *,
    course_root: Path,
    config_path: Path | None,
    prairielearn_path: Path | None,
) -> tuple[Path, str, str]:
    target = config_path if config_path is not None else course_root / "pyproject.toml"
    if not target.is_file():
        raise HarnessError(f"Configuration file does not exist: {target}")

    selector = value.strip()
    if _FULL_COMMIT.fullmatch(selector):
        commit = selector.lower()
        if prairielearn_path is not None:
            commit = resolve_local_selector(prairielearn_path.resolve(), commit)
        selector = commit
    else:
        if _PRAIRIELEARN_RELEASE_TAG.fullmatch(selector) is None:
            raise HarnessError(
                "REVISION must be a full 40-character commit SHA or a PrairieLearn "
                "release tag such as 3.2.0"
            )
        if prairielearn_path is not None:
            commit = resolve_local_tag(prairielearn_path.resolve(), selector)
        else:
            active = active_runtime()
            url = (
                active.identity.url
                if active is not None
                else installed_prairielearn_source(course_root).url
            )
            commit = resolve_remote_tag(url, selector)
    path = set_prairielearn_version(selector, config_path, course_root=course_root)
    return path, selector, commit


def show_instances(
    *,
    course_root: Path,
    config_path: Path | None = None,
    prairielearn_path: Path | None = None,
    prairielearn_version: str | None = None,
    refresh: bool = False,
    console: Console | None = None,
) -> None:
    """Render configured, active, and cached PrairieLearn revisions."""

    if refresh and prairielearn_path is not None:
        raise ValueError("--refresh cannot be used with --prairielearn-path")
    root = course_root.resolve()
    config = load_config(config_path, course_root=root)
    selector = prairielearn_version or config.prairielearn_version
    active = active_runtime()
    installed = (
        PrairieLearnSource(active.identity.url, active.identity.commit)
        if active is not None
        else None
    )
    caches = discover_managed_caches()

    configured_commit: str | None = None
    if prairielearn_path is not None:
        local = prairielearn_path.resolve()
        configured_url = _local_source_url(local)
        configured_commit = resolve_local_selector(local, selector)
        configured_location = os.fspath(local)
        cached: tuple[str, ...] = ()
        ready: frozenset[str] = frozenset()
    else:
        if installed is None:
            installed = installed_prairielearn_source(root)
        managed = PrairieLearnRepository(installed)
        current_cache = next(
            (cache for cache in caches if cache.url == installed.url), None
        )
        cached = current_cache.commits if current_cache is not None else ()
        ready = (
            current_cache.runtime_ready if current_cache is not None else frozenset()
        )
        configured_url = installed.url
        configured_location = os.fspath(managed.cache_path)
        if _FULL_COMMIT.fullmatch(selector):
            configured_commit = selector.lower()
        elif refresh:
            configured_commit = resolve_remote_selector(installed.url, selector)

    table = Table(title="PrairieLearn instances")
    table.add_column("Kind", no_wrap=True)
    table.add_column("Source", overflow="fold")
    table.add_column("Selector", overflow="fold")
    table.add_column("Commit", overflow="fold")
    table.add_column("State", overflow="fold")
    table.add_column("Location", overflow="fold")

    if active is not None:
        table.add_row(
            "active",
            active.identity.url,
            active.identity.selector,
            _display_commit(active.identity.commit),
            "runtime active",
            os.fspath(active.root),
        )
    elif installed is not None:
        table.add_row(
            "active",
            installed.url,
            installed.commit,
            _display_commit(installed.commit),
            "installed package",
            "current environment",
        )

    if configured_commit is None:
        configured_state = "refresh required"
    elif prairielearn_path is not None:
        configured_state = "local runtime source"
    elif configured_commit in ready:
        configured_state = "runtime ready"
    elif configured_commit in cached:
        configured_state = "legacy/partial cache"
    else:
        configured_state = "not cached"
    table.add_row(
        "configured",
        configured_url,
        selector,
        _display_commit(configured_commit),
        configured_state,
        configured_location,
    )

    for cache in caches:
        for commit in sorted(set(cache.commits) | cache.runtime_ready):
            table.add_row(
                "cache",
                cache.url,
                "exact",
                _display_commit(commit),
                (
                    "runtime ready"
                    if commit in cache.runtime_ready
                    else "legacy/partial cache"
                ),
                os.fspath(cache.path),
            )

    (console or Console()).print(table)


def main(argv: Sequence[str] | None = None) -> int:
    """Compatibility wrapper around the unified Cyclopts application."""

    from .cli import main as cli_main

    return cli_main(["instances", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    raise SystemExit(main())
