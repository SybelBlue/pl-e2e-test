"""Stable test-suite sharding helpers."""

from __future__ import annotations

import argparse
from collections.abc import Hashable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Shard:
    """A one-based shard index and the total number of shards."""

    index: int
    count: int

    def __str__(self) -> str:
        return f"{self.index}/{self.count}"


def parse_shard(value: str) -> Shard:
    """Parse an ``INDEX/COUNT`` shard specification."""

    parts = value.split("/")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("must use INDEX/COUNT format")
    try:
        index, count = (int(part) for part in parts)
    except ValueError:
        raise argparse.ArgumentTypeError("index and count must be integers") from None
    if count < 1:
        raise argparse.ArgumentTypeError("count must be at least 1")
    if index < 1 or index > count:
        raise argparse.ArgumentTypeError(f"index must be between 1 and {count}")
    return Shard(index=index, count=count)


def selected_group_keys(keys: Sequence[Hashable], shard: Shard) -> set[Hashable]:
    """Select stable first-seen groups for *shard* using round-robin assignment."""

    unique_keys = list(dict.fromkeys(keys))
    return {
        key
        for position, key in enumerate(unique_keys)
        if position % shard.count == shard.index - 1
    }
