"""Show, configure, or clear PrairieLearn revisions available to pl-e2e-test."""

from __future__ import annotations

import argparse
import os
import re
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
    clear_managed_cache,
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
                "--set must be a full 40-character commit SHA or a PrairieLearn "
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
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--clear-cache",
        action="store_true",
        help="remove all cached PrairieLearn instances and exit",
    )
    action.add_argument(
        "--set",
        dest="set_version",
        metavar="REVISION",
        help="validate and save a full commit SHA or PrairieLearn release tag",
    )
    action.add_argument(
        "--refresh",
        action="store_true",
        help="resolve the configured moving selector against its Git remote",
    )
    args = parser.parse_args(argv)
    if args.refresh and args.prairielearn_path is not None:
        parser.error("--refresh cannot be used with --prairielearn-path")
    if args.set_version is not None and args.prairielearn_version is not None:
        parser.error("--set cannot be used with --prairielearn-version")
    if args.clear_cache:
        try:
            cache_root = clear_managed_cache()
        except (HarnessError, OSError) as exc:
            parser.error(str(exc))
        Console().print(f"Cleared PrairieLearn instance cache at {cache_root}")
        return 0
    root = args.course_root.resolve()
    if args.set_version is not None:
        try:
            path, selector, commit = _set_configured_version(
                args.set_version,
                course_root=root,
                config_path=args.config,
                prairielearn_path=args.prairielearn_path,
            )
        except (HarnessError, OSError, TypeError, ValueError) as exc:
            parser.error(str(exc))
        Console().print(
            f"Set tool.pl-e2e-test.prairielearnVersion to {selector!r} in {path} "
            f"(commit {commit})"
        )
        return 0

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
