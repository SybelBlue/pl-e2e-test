from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import pytest

from prairielearn_e2e import backend, repository
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.repository import PrairieLearnSource

from .stub_git import _StubGitBackend


class FakeDistribution:
    def __init__(self, direct_url: str | None) -> None:
        self.direct_url = direct_url

    def read_text(self, filename: str) -> str | None:
        assert filename == "direct_url.json"
        return self.direct_url


def example_files() -> dict[str, str]:
    return {
        "pl-example/info.json": '{"controller":"pl-example.py"}',
        "pl-example/pl-example.py": "VALUE = 1\n",
    }


def fake_lock(path: Path, timeout: float) -> nullcontext[None]:
    del path, timeout
    return nullcontext()


def fake_repository(
    source: PrairieLearnSource,
    git_backend: _StubGitBackend,
    cache_root: Path,
) -> repository.PrairieLearnRepository:
    return repository.PrairieLearnRepository(
        source,
        cache_root=cache_root,
        _git=git_backend,
        _lock_factory=fake_lock,
    )


def test_installed_source_prefers_direct_url(
    monkeypatch: pytest.MonkeyPatch, fs_root: Path
) -> None:
    direct_commit = "a" * 40
    monkeypatch.setattr(
        repository,
        "distribution",
        lambda name: FakeDistribution(
            '{"url":"ssh://git@example.test/fork.git",'
            '"vcs_info":{"vcs":"git","commit_id":"'
            f"{direct_commit}"
            '"}}'
        ),
    )
    (fs_root / "uv.lock").write_text(
        '[[package]]\nname = "prairielearn"\n'
        'source = { git = "https://example.test/upstream.git#'
        f"{'b' * 40}"
        '" }\n'
    )

    assert repository.installed_prairielearn_source(fs_root) == PrairieLearnSource(
        url="ssh://git@example.test/fork.git", commit=direct_commit
    )


def test_installed_source_falls_back_to_lock_and_cleans_uv_parameters(
    monkeypatch: pytest.MonkeyPatch, fs_root: Path
) -> None:
    commit = "b" * 40
    monkeypatch.setattr(
        repository, "distribution", lambda name: FakeDistribution("not json")
    )
    (fs_root / "uv.lock").write_text(
        '[[package]]\nname = "prairielearn"\n'
        'source = { git = "https://example.test/fork.git?token=value&rev=main'
        f"&subdirectory=apps%2Fprairielearn%2Fpython#{commit}"
        '" }\n'
    )

    assert repository.installed_prairielearn_source(fs_root) == PrairieLearnSource(
        url="https://example.test/fork.git?token=value", commit=commit
    )


@pytest.mark.parametrize("direct_url", [None, "not json", "{}"])
def test_installed_source_rejects_missing_metadata(
    monkeypatch: pytest.MonkeyPatch, fs_root: Path, direct_url: str | None
) -> None:
    monkeypatch.setattr(
        repository, "distribution", lambda name: FakeDistribution(direct_url)
    )

    with pytest.raises(HarnessError, match="Git source and revision"):
        repository.installed_prairielearn_source(fs_root)


def test_managed_cache_fetches_and_reuses_exact_commit(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "c" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    cache_root = fs_root / "cache"
    managed = fake_repository(source, git_backend, cache_root)

    first = managed.materialize(fs_root / "first")
    cache = managed.cache_path

    assert (first / "pl-example/pl-example.py").read_text() == "VALUE = 1\n"
    assert git_backend.is_bare_repository(cache)
    assert git_backend.origin_url(cache) == source.url
    assert git_backend.has_commit(cache, source.commit)
    assert len(git_backend.fetches) == 1

    second = managed.materialize_cached(fs_root / "second")
    assert (second / "pl-example/info.json").is_file()
    assert len(git_backend.fetches) == 1
    assert len(git_backend.archives) == 2


def test_cache_paths_are_isolated_by_source_url(fs_root: Path) -> None:
    commit = "d" * 40

    assert (
        repository.PrairieLearnRepository(
            PrairieLearnSource("https://example.test/first.git", commit),
            cache_root=fs_root,
        ).cache_path
        != repository.PrairieLearnRepository(
            PrairieLearnSource("https://example.test/second.git", commit),
            cache_root=fs_root,
        ).cache_path
    )


def test_failed_cache_initialization_is_atomic_and_actionable(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/missing.git", "e" * 40)
    cache_root = fs_root / "cache"
    managed = fake_repository(source, git_backend, cache_root)
    cache = managed.cache_path

    with pytest.raises(HarnessError) as error:
        managed.materialize_cached(fs_root / "elements")

    message = str(error.value)
    assert source.url in message
    assert source.commit in message
    assert str(cache) in message
    assert "--prairielearn-path" in message
    assert not cache.exists()
    assert list(cache.parent.glob(f".{cache.stem}-*")) == []


def test_invalid_existing_cache_is_not_deleted(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "f" * 40)
    cache_root = fs_root / "cache"
    managed = fake_repository(source, git_backend, cache_root)
    cache = managed.cache_path
    cache.mkdir(parents=True)
    marker = cache / "keep"
    marker.write_text("user data")

    with pytest.raises(HarnessError, match="remove it and retry"):
        managed.materialize_cached(fs_root / "elements")

    assert marker.read_text() == "user data"


def test_managed_cache_serializes_repository_operations(tmp_path: Path) -> None:
    git_backend = _StubGitBackend(archive_delay=0.05)
    source = PrairieLearnSource("https://example.test/upstream.git", "1" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = repository.PrairieLearnRepository(
        source,
        cache_root=tmp_path / "cache",
        _git=git_backend,
    )

    def materialize(index: int) -> Path:
        return managed.materialize_cached(tmp_path / f"elements-{index}")

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(materialize, range(2)))

    assert results == [
        tmp_path / "elements-0/elements",
        tmp_path / "elements-1/elements",
    ]
    assert git_backend.maximum_active_archives == 1
    assert len(git_backend.fetches) == 1


def test_managed_cache_reports_lock_timeout(fs_root: Path) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "2" * 40)

    class TimingOutLock:
        def __enter__(self) -> None:
            raise repository.Timeout("cache.lock")

        def __exit__(self, *args: object) -> None:
            pass

    def timing_out_lock(path: Path, timeout: float) -> TimingOutLock:
        del path, timeout
        return TimingOutLock()

    with pytest.raises(HarnessError, match="Timed out after 120 seconds"):
        repository.PrairieLearnRepository(
            source,
            cache_root=fs_root / "cache",
            _lock_factory=timing_out_lock,
        ).materialize_cached(fs_root / "elements")


def test_managed_cache_archive_failure_suggests_repository_override(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "3" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    git_backend.archive_failures.add((source.url, source.commit))
    managed = fake_repository(source, git_backend, fs_root / "cache")

    with pytest.raises(HarnessError) as error:
        managed.materialize_cached(fs_root / "elements")

    assert source.url in str(error.value)
    assert source.commit in str(error.value)
    assert "--prairielearn-path" in str(error.value)


def test_backend_uses_managed_cache_without_override(
    monkeypatch: pytest.MonkeyPatch, fs_root: Path
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "4" * 40)
    elements = fs_root / "cached-elements"
    element = elements / "pl-example"
    element.mkdir(parents=True)
    (element / "info.json").write_text('{"controller":"pl-example.py"}')
    calls: list[tuple[PrairieLearnSource, Path, str | Path | None]] = []
    monkeypatch.setattr(backend, "installed_prairielearn_source", lambda root: source)

    class FakeRepository:
        def __init__(self, selected: PrairieLearnSource) -> None:
            self.source = selected

        def materialize(
            self, destination: Path, clone_path: str | Path | None = None
        ) -> Path:
            calls.append((self.source, destination, clone_path))
            return elements

    monkeypatch.setattr(backend, "PrairieLearnRepository", FakeRepository)

    result = backend.PrairieLearnBackend.from_environment(
        fs_root, fs_root / "materialized"
    )

    assert result.commit == source.commit
    assert calls == [(source, fs_root / "materialized", None)]


def test_backend_forwards_explicit_repository_override(
    monkeypatch: pytest.MonkeyPatch, fs_root: Path
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "7" * 40)
    elements = fs_root / "cached-elements"
    element = elements / "pl-example"
    element.mkdir(parents=True)
    (element / "info.json").write_text('{"controller":"pl-example.py"}')
    override = fs_root / "override"
    calls: list[tuple[Path, str | Path | None]] = []
    monkeypatch.setattr(backend, "installed_prairielearn_source", lambda root: source)

    class FakeRepository:
        def __init__(self, selected: PrairieLearnSource) -> None:
            assert selected == source

        def materialize(
            self, destination: Path, clone_path: str | Path | None = None
        ) -> Path:
            calls.append((destination, clone_path))
            return elements

    monkeypatch.setattr(backend, "PrairieLearnRepository", FakeRepository)

    result = backend.PrairieLearnBackend.from_environment(
        fs_root, fs_root / "materialized", override
    )

    assert result.commit == source.commit
    assert calls == [(fs_root / "materialized", override)]


@pytest.mark.parametrize("bare", [False, True])
def test_explicit_repository_accepts_worktrees_and_bare_repositories(
    fs_root: Path, git_backend: _StubGitBackend, bare: bool
) -> None:
    source = PrairieLearnSource("https://example.test/fork.git", "5" * 40)
    selected = fs_root / ("bare.git" if bare else "worktree")
    git_backend.register_revision(source.url, source.commit, example_files())
    git_backend.create_repository(selected, source.url, (source.commit,), bare=bare)

    managed = fake_repository(source, git_backend, fs_root / "cache")
    elements = managed.materialize(fs_root / "materialized", selected)

    assert (elements / "pl-example/info.json").is_file()
    assert git_backend.fetches == []


def test_explicit_repository_missing_commit_fails_without_fetch(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/fork.git", "6" * 40)
    selected = fs_root / "worktree"
    git_backend.create_repository(selected, source.url, bare=False)
    managed = fake_repository(source, git_backend, fs_root / "cache")

    with pytest.raises(HarnessError, match="authoritative and will not be fetched"):
        managed.materialize_clone(selected, fs_root / "elements")

    assert git_backend.fetches == []
