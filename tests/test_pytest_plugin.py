from __future__ import annotations

from typing import Any, cast

import pytest

from prairielearn_e2e import pytest_plugin


class FakeConfig:
    def __init__(self, prairielearn_path: str | None) -> None:
        self.options: dict[str, Any] = {
            "question_path": ["questions/example"],
            "fuzz_seeds": True,
            "fuzz_seed": 12345,
            "seed_replay_command": "pl-e2e-test",
            "prairielearn_path": prairielearn_path,
            "seed_count": 1,
        }

    def getoption(self, name: str) -> Any:
        return self.options[name]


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
