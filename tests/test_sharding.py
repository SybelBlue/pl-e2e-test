from __future__ import annotations

import argparse
from types import SimpleNamespace
from typing import Any, cast

import pytest

from prairielearn_e2e import pytest_plugin
from prairielearn_e2e.sharding import Shard, parse_shard, selected_group_keys


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1/1", Shard(1, 1)), ("2/7", Shard(2, 7))],
)
def test_parse_shard(value: str, expected: Shard) -> None:
    assert parse_shard(value) == expected
    assert str(expected) == value


@pytest.mark.parametrize("value", ["1", "1/2/3", "x/2", "0/2", "3/2", "1/0"])
def test_parse_shard_rejects_invalid_values(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_shard(value)


def test_group_selection_is_balanced_disjoint_and_stable() -> None:
    units = [("question", index) for index in range(11)]
    keys = units * 4
    selections = [selected_group_keys(keys, Shard(index, 3)) for index in range(1, 4)]

    assert set.union(*selections) == set(units)
    assert not selections[0] & selections[1]
    assert not selections[0] & selections[2]
    assert not selections[1] & selections[2]
    assert max(map(len, selections)) - min(map(len, selections)) == 1
    assert selections == [
        selected_group_keys(keys, Shard(index, 3)) for index in range(1, 4)
    ]


class FakeHook:
    def __init__(self) -> None:
        self.deselected: list[Any] = []

    def pytest_deselected(self, *, items: list[Any]) -> None:
        self.deselected.extend(items)


class FakeConfig:
    def __init__(self, shard: Shard) -> None:
        self.shard = shard
        self.stash: dict[object, object] = {}
        self.hook = FakeHook()

    def getoption(self, name: str) -> object:
        assert name == "shard"
        return self.shard


def _item(method: str, qid: str, seed: int) -> SimpleNamespace:
    return SimpleNamespace(
        nodeid=f"suite.py::test_{method}[{qid}[seed={seed}]]",
        callspec=SimpleNamespace(
            params={"question_variant": (SimpleNamespace(qid=qid), seed)}
        ),
    )


def test_collection_sharding_keeps_lifecycle_checks_together() -> None:
    units = [("a", 0), ("a", 1), ("b", 0)]
    items = [
        _item(method, qid, seed)
        for method in ("generate", "prepare", "render", "grade")
        for qid, seed in units
    ]
    config = FakeConfig(Shard(2, 2))

    pytest_plugin.pytest_collection_modifyitems(
        cast(pytest.Config, config), cast(list[pytest.Item], items)
    )

    assert len(items) == 4
    assert all("a[seed=1]" in item.nodeid for item in items)
    assert len(config.hook.deselected) == 8


def test_more_shards_than_groups_selects_an_empty_shard() -> None:
    assert selected_group_keys([("only", 0)] * 4, Shard(3, 4)) == set()
