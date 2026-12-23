"""Refactor watch mode: fixed seed snapshots, file routing, and terminal UI."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ._engine import CycleReport, WatchEngine, WatchEvent, WatchSelector, run_watch

__all__ = ("CycleReport", "WatchEngine", "WatchEvent", "WatchSelector", "run_watch")


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(name)
    value = getattr(import_module("._engine", __name__), name)
    globals()[name] = value
    return value
