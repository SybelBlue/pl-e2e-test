from __future__ import annotations

import io
from pathlib import Path

import pytest
from rich.console import Console

from prairielearn_e2e import instances
from prairielearn_e2e.config import HarnessConfig
from prairielearn_e2e.repository import (
    CachedPrairieLearnRepository,
    PrairieLearnSource,
)


class FakeRepository:
    def __init__(self, source: PrairieLearnSource) -> None:
        self.source = source
        self.cache_path = Path("/cache/prairielearn.git")

    def cached_commits(self) -> tuple[str, ...]:
        return ("b" * 40, "c" * 40)

    def runtime_ready_commits(self) -> frozenset[str]:
        return frozenset({"c" * 40})


@pytest.fixture
def inventory(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    output = io.StringIO()
    monkeypatch.setattr(
        instances,
        "Console",
        lambda: Console(file=output, width=240, force_terminal=False),
    )
    monkeypatch.setattr(
        instances,
        "load_config",
        lambda *args, **kwargs: HarnessConfig(prairielearn_version="latest"),
    )
    monkeypatch.setattr(
        instances,
        "installed_prairielearn_source",
        lambda root: PrairieLearnSource(
            "https://example.test/PrairieLearn.git", "a" * 40
        ),
    )
    monkeypatch.setattr(instances, "PrairieLearnRepository", FakeRepository)
    monkeypatch.setattr(
        instances,
        "discover_managed_caches",
        lambda: (
            CachedPrairieLearnRepository(
                "https://example.test/PrairieLearn.git",
                Path("/cache/prairielearn.git"),
                ("b" * 40, "c" * 40),
                frozenset({"c" * 40}),
            ),
        ),
    )
    monkeypatch.setattr(instances, "active_runtime", lambda: None)
    return output


def test_instances_is_local_only_by_default(
    monkeypatch: pytest.MonkeyPatch, inventory: io.StringIO, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        instances,
        "resolve_remote_selector",
        lambda *args: pytest.fail("local inventory must not contact the remote"),
    )

    assert instances.main(["--course-root", str(tmp_path)]) == 0

    rendered = inventory.getvalue()
    assert "refresh required" in rendered
    assert ("b" * 12) in rendered
    assert "legacy/partial cache" in rendered
    assert "runtime ready" in rendered


def test_instances_refresh_resolves_moving_selector(
    monkeypatch: pytest.MonkeyPatch, inventory: io.StringIO, tmp_path: Path
) -> None:
    calls: list[tuple[str, str]] = []

    def resolve(url: str, selector: str) -> str:
        calls.append((url, selector))
        return "c" * 40

    monkeypatch.setattr(instances, "resolve_remote_selector", resolve)

    assert instances.main(["--course-root", str(tmp_path), "--refresh"]) == 0

    assert calls == [("https://example.test/PrairieLearn.git", "latest")]
    assert "runtime ready" in inventory.getvalue()


def test_instances_local_override_never_refreshes_remote(
    monkeypatch: pytest.MonkeyPatch, inventory: io.StringIO, tmp_path: Path
) -> None:
    local = tmp_path / "PrairieLearn"
    local.mkdir()
    monkeypatch.setattr(instances, "_local_source_url", lambda root: root.as_uri())
    monkeypatch.setattr(
        instances, "resolve_local_selector", lambda root, selector: "d" * 40
    )
    monkeypatch.setattr(
        instances,
        "resolve_remote_selector",
        lambda *args: pytest.fail("local override must not contact the remote"),
    )

    assert (
        instances.main(
            [
                "--course-root",
                str(tmp_path),
                "--prairielearn-path",
                str(local),
                "--refresh",
            ]
        )
        == 0
    )

    assert "local runtime source" in inventory.getvalue()


def test_instances_rejects_abbreviated_runtime_options(
    inventory: io.StringIO,
) -> None:
    with pytest.raises(SystemExit) as error:
        instances.main(["--prairielearn-v", "release"])

    assert error.value.code == 2
