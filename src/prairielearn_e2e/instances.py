"""Show or clear PrairieLearn sources and revisions available to pl-e2e-test."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

from rich.console import Console
from rich.table import Table

from ._git import _FULL_COMMIT
from .config import load_config
from .errors import HarnessError
from .repository import (
    PrairieLearnRepository,
    PrairieLearnSource,
    clear_managed_cache,
    discover_managed_caches,
    installed_prairielearn_source,
)
from .runtime import (
    _local_source_url,
    active_runtime,
    resolve_local_selector,
    resolve_remote_selector,
)


def _display_commit(commit: str | None) -> str:
    return commit if commit else "—"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pl-e2e-test instances", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--course-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--config", type=Path, help="TOML config (default: COURSE_ROOT/pyproject.toml)"
    )
    parser.add_argument("--prairielearn-path", type=Path)
    parser.add_argument("--prairielearn-version")
    parser.add_argument(
        "--clear-cache",
        action="store_true",
        help="remove all cached PrairieLearn instances and exit",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="resolve the configured moving selector against its Git remote",
    )
    args = parser.parse_args(argv)
    if args.refresh and args.prairielearn_path is not None:
        parser.error("--refresh cannot be used with --prairielearn-path")
    if args.clear_cache:
        try:
            cache_root = clear_managed_cache()
        except (HarnessError, OSError) as exc:
            parser.error(str(exc))
        Console().print(f"Cleared PrairieLearn instance cache at {cache_root}")
        return 0
    root = args.course_root.resolve()

    try:
        config = load_config(args.config, course_root=root)
        selector = args.prairielearn_version or config.prairielearn_version
        active = active_runtime()
        installed = (
            PrairieLearnSource(active.identity.url, active.identity.commit)
            if active is not None
            else None
        )
        caches = discover_managed_caches()

        configured_commit: str | None = None
        if args.prairielearn_path is not None:
            local = args.prairielearn_path.resolve()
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
                current_cache.runtime_ready
                if current_cache is not None
                else frozenset()
            )
            configured_url = installed.url
            configured_location = os.fspath(managed.cache_path)
            if _FULL_COMMIT.fullmatch(selector):
                configured_commit = selector.lower()
            elif args.refresh:
                configured_commit = resolve_remote_selector(installed.url, selector)
    except (HarnessError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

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
    elif args.prairielearn_path is not None:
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

    Console().print(table)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
