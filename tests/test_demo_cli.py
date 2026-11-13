from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "demo_cli.py"


def test_demo_lists_cases() -> None:
    result = subprocess.run(
        [sys.executable, SCRIPT, "--list"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert "mixed" in result.stdout.splitlines()
    assert "collection-error" in result.stdout.splitlines()
    assert "shards" in result.stdout.splitlines()


def test_mixed_demo_uses_native_reporter() -> None:
    result = subprocess.run(
        [sys.executable, SCRIPT, "--color", "never", "mixed"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert "Running 6 tests" in result.stdout
    assert "captured stdout from the failing test" in result.stdout
    assert result.stdout.count("captured stdout from the failing test\n") == 1
    assert "example lifecycle warning" in result.stdout
    assert "1 failed, 2 passed, 1 skipped, 1 xfailed, 1 xpassed" in result.stdout
    assert "test session starts" not in result.stdout
    assert result.stderr == ""


def test_shard_demo_has_one_aggregate_progress_bar() -> None:
    result = subprocess.run(
        [sys.executable, SCRIPT, "--color", "never", "shards"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert "Shards" in result.stdout
    assert "4/4" in result.stdout
    assert "3 passed, 1 failed" in result.stdout
    assert all(f"Shard {index}/4" not in result.stdout for index in range(1, 5))
    assert "exit status: 1" in result.stdout


def test_failed_shard_demo_uses_a_red_aggregate_bar() -> None:
    result = subprocess.run(
        [sys.executable, SCRIPT, "--color", "always", "shards"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert "\x1b[31m" in result.stdout
    assert "3 passed, 1 failed" in result.stdout
