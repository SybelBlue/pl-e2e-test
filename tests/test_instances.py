from __future__ import annotations

import io
from pathlib import Path

import pytest
from rich.console import Console

from prairielearn_e2e import cli, instances, repository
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


def _show(inventory: io.StringIO, **kwargs: object) -> None:
    instances.show_instances(
        console=Console(file=inventory, width=240, force_terminal=False),
        **kwargs,  # type: ignore[arg-type]
    )


def test_instances_is_local_only_by_default(
    monkeypatch: pytest.MonkeyPatch, inventory: io.StringIO, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        instances,
        "resolve_remote_selector",
        lambda *args: pytest.fail("local inventory must not contact the remote"),
    )

    _show(inventory, course_root=tmp_path)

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

    _show(inventory, course_root=tmp_path, refresh=True)

    assert calls == [("https://example.test/PrairieLearn.git", "latest")]
    assert "runtime ready" in inventory.getvalue()


def test_instances_clear_cache_is_a_standalone_action(
    monkeypatch: pytest.MonkeyPatch,
    inventory: io.StringIO,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del inventory
    cache_root = tmp_path / "cache" / "prairielearn"
    calls: list[None] = []

    def clear() -> Path:
        calls.append(None)
        return cache_root

    monkeypatch.setattr(repository, "clear_managed_cache", clear)
    monkeypatch.setattr(
        instances,
        "load_config",
        lambda *args, **kwargs: pytest.fail(
            "clearing the cache must not require course configuration"
        ),
    )

    assert cli.main(["cache", "clean"]) == 0

    assert calls == [None]
    rendered = capsys.readouterr().out
    assert "Cleared PrairieLearn instance cache" in rendered
    assert str(cache_root) in rendered


def test_instances_set_writes_a_full_commit_without_remote_access(
    monkeypatch: pytest.MonkeyPatch,
    inventory: io.StringIO,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del inventory
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text('[project]\nname = "course"\n', encoding="utf-8")
    commit = "A" * 40
    monkeypatch.setattr(
        instances,
        "installed_prairielearn_source",
        lambda root: pytest.fail("full commits do not require remote validation"),
    )

    assert cli.main(["version", commit, "--course-root", str(tmp_path)]) == 0

    contents = config_path.read_text(encoding="utf-8")
    assert f'prairielearnVersion = "{commit.lower()}"' in contents
    rendered = capsys.readouterr().out
    assert "Set tool.pl-e2e-test.prairielearnVersion" in rendered
    assert commit.lower() in rendered


def test_instances_set_validates_and_writes_a_release_tag(
    monkeypatch: pytest.MonkeyPatch,
    inventory: io.StringIO,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del inventory
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        '[tool.pl-e2e-test]\nprairielearnVersion = "2.0.0"\n', encoding="utf-8"
    )
    calls: list[tuple[str, str]] = []

    def resolve(url: str, tag: str) -> str:
        calls.append((url, tag))
        return "d" * 40

    monkeypatch.setattr(instances, "resolve_remote_tag", resolve)

    assert cli.main(["version", "3.2.0", "--course-root", str(tmp_path)]) == 0

    assert calls == [("https://example.test/PrairieLearn.git", "3.2.0")]
    assert 'prairielearnVersion = "3.2.0"' in config_path.read_text(encoding="utf-8")
    assert "commit " + ("d" * 40) in capsys.readouterr().out


def test_instances_set_rejects_branches_without_changing_toml(
    monkeypatch: pytest.MonkeyPatch, inventory: io.StringIO, tmp_path: Path
) -> None:
    config_path = tmp_path / "pyproject.toml"
    original = '[tool.pl-e2e-test]\nprairielearnVersion = "2.0.0"\n'
    config_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(
        instances,
        "resolve_remote_tag",
        lambda *args: pytest.fail("non-release names must be rejected locally"),
    )

    assert cli.main(["version", "main", "--course-root", str(tmp_path)]) == 2
    assert config_path.read_text(encoding="utf-8") == original


def test_instances_set_requires_an_existing_config(
    inventory: io.StringIO, tmp_path: Path
) -> None:
    assert (
        cli.main(["version", "a" * 40, "--course-root", str(tmp_path)]) == 2
    )
    assert not (tmp_path / "pyproject.toml").exists()


def test_instances_rejects_refresh_with_a_local_override(
    monkeypatch: pytest.MonkeyPatch, inventory: io.StringIO, tmp_path: Path
) -> None:
    local = tmp_path / "PrairieLearn"
    local.mkdir()
    monkeypatch.setattr(instances, "_local_source_url", lambda root: root.as_uri())
    monkeypatch.setattr(
        instances, "resolve_local_selector", lambda root, selector: "d" * 40
    )
    with pytest.raises(ValueError, match="--refresh"):
        _show(
            inventory,
            course_root=tmp_path,
            prairielearn_path=local,
            refresh=True,
        )


def test_instances_uses_a_local_override_without_remote_access(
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

    _show(
        inventory,
        course_root=tmp_path,
        prairielearn_path=local,
    )
    assert "local runtime source" in inventory.getvalue()


def test_local_override_does_not_require_an_installed_source(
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
        "installed_prairielearn_source",
        lambda root: pytest.fail("local overrides do not need an installed source"),
    )

    _show(
        inventory,
        course_root=tmp_path,
        prairielearn_path=local,
    )
    rendered = inventory.getvalue()
    assert "local runtime source" in rendered


def test_runtime_only_revision_is_reported_as_ready(
    monkeypatch: pytest.MonkeyPatch, inventory: io.StringIO, tmp_path: Path
) -> None:
    commit = "d" * 40
    monkeypatch.setattr(
        instances,
        "discover_managed_caches",
        lambda: (
            CachedPrairieLearnRepository(
                "https://example.test/PrairieLearn.git",
                Path("/cache/prairielearn.git"),
                (),
                frozenset({commit}),
            ),
        ),
    )

    _show(
        inventory,
        course_root=tmp_path,
        prairielearn_version=commit,
    )
    rendered = inventory.getvalue()
    assert rendered.count("runtime ready") == 2
    assert commit[:12] in rendered


def test_instances_rejects_abbreviated_runtime_options(
    inventory: io.StringIO,
) -> None:
    assert cli.main(["instances", "--prairielearn-v", "release"]) == 2
