from __future__ import annotations

from typing import Any, cast

import pytest

from prairielearn_e2e import pytest_plugin
from prairielearn_e2e.sharding import Shard


class FakeConfig:
    def __init__(self, prairielearn_path: str | None) -> None:
        self.options: dict[str, Any] = {
            "e2e_config": None,
            "course_root": None,
            "question_path": ["questions/example"],
            "fuzz_seeds": True,
            "fuzz_seed": 12345,
            "seed_replay_command": "pl-e2e-test",
            "prairielearn_path": prairielearn_path,
            "seed_count": 1,
            "shard": None,
            "shard_report": None,
        }
        self.stash: dict[object, object] = {}

    def getoption(self, name: str) -> Any:
        return self.options[name]

    def addinivalue_line(self, name: str, line: str) -> None:
        del name, line


@pytest.mark.parametrize(
    ("prairielearn_path", "expected_replay"),
    [
        (None, "Replay with: pl-e2e-test --fuzz-seed 12345"),
        (
            "/tmp/PrairieLearn clone",
            (
                "Replay with: pl-e2e-test --fuzz-seed 12345 "
                "--prairielearn-path '/tmp/PrairieLearn clone'"
            ),
        ),
    ],
)
def test_replay_command_uses_selected_repository_source(
    prairielearn_path: str | None, expected_replay: str
) -> None:
    header = pytest_plugin.pytest_report_header(
        cast(pytest.Config, FakeConfig(prairielearn_path))
    )

    assert header is not None
    assert expected_replay in header.splitlines()


def test_report_header_includes_shard_and_exact_replay() -> None:
    config = FakeConfig(None)
    config.options["shard"] = Shard(2, 4)

    header = pytest_plugin.pytest_report_header(cast(pytest.Config, config))

    assert header is not None
    assert "E2E shard: 2/4" in header.splitlines()
    assert "Replay with: pl-e2e-test --fuzz-seed 12345 --shard 2/4" in header


def test_shard_report_requires_sharding() -> None:
    config = FakeConfig(None)
    config.options["fuzz_seeds"] = False
    config.options["fuzz_seed"] = None
    config.options["shard_report"] = "report.json"

    with pytest.raises(pytest.UsageError, match="--shard-report requires --shard"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_sharded_random_fuzzing_requires_shared_seed() -> None:
    config = FakeConfig(None)
    config.options["fuzz_seeds"] = True
    config.options["fuzz_seed"] = None
    config.options["shard"] = Shard(1, 2)

    with pytest.raises(pytest.UsageError, match="explicit shared --fuzz-seed"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))
