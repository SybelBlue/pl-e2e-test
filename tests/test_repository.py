from __future__ import annotations

import os
import shutil
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Event

import pytest

from pl_e2e_test import backend, repository
from pl_e2e_test.errors import HarnessError
from pl_e2e_test.repository import PrairieLearnSource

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


def test_managed_cache_materializes_selective_runtime(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "8" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = fake_repository(source, git_backend, fs_root / "cache")

    runtime = managed.materialize_runtime(fs_root / "runtime")
    second = managed.materialize_runtime(fs_root / "runtime-again")

    assert (runtime.python_path / "pyproject.toml").is_file()
    assert (runtime.elements_path / "pl-example/info.json").is_file()
    assert second.elements_path.is_dir()
    assert repository._runtime_ready_commits(managed.runtime_path.parent) == frozenset()
    assert git_backend.runtime_archives == [
        (managed.cache_path, source.commit),
        (managed.cache_path, source.commit),
    ]
    assert git_backend.archives == []
    assert len(git_backend.fetches) == 1


def test_persistent_runtime_is_materialized_once_at_a_stable_path(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "b" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = fake_repository(source, git_backend, fs_root / "cache")

    first = managed.materialize_runtime()
    second = managed.materialize_runtime()

    assert first == second
    assert first.python_path == managed.runtime_path / "python"
    assert first.elements_path == managed.runtime_path / "elements"
    assert git_backend.runtime_archives == [(managed.cache_path, source.commit)]
    assert repository._runtime_ready_commits(managed.runtime_path.parent) == {
        source.commit
    }
    shutil.rmtree(managed.runtime_path)
    assert repository._runtime_ready_commits(managed.runtime_path.parent) == frozenset()


def test_question_schema_is_fetched_once_without_rehydrating_runtime(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "c" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = fake_repository(source, git_backend, fs_root / "cache")
    managed.materialize_runtime()

    schema = managed.materialize_question_schema()
    assert schema.read_bytes() == b"{}"
    assert stat.S_IMODE(schema.stat().st_mode) == 0o644
    shutil.rmtree(managed.cache_path)
    assert managed.materialize_question_schema() == schema
    assert git_backend.schema_reads == [(managed.cache_path, source.commit)]
    assert git_backend.runtime_archives == [(managed.cache_path, source.commit)]
    assert len(git_backend.fetches) == 1


def test_question_schema_failure_names_selected_revision(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "c" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    git_backend.schema_failures.add((source.url, source.commit))
    managed = fake_repository(source, git_backend, fs_root / "cache")

    with pytest.raises(HarnessError, match="Unable to read infoQuestion.json") as exc:
        managed.materialize_question_schema()
    assert source.commit in str(exc.value)
    assert "infoQuestion.json is missing" in str(exc.value)


def test_question_schema_uses_authoritative_local_repository(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/fork.git", "a" * 40)
    selected = fs_root / "worktree"
    git_backend.register_revision(source.url, source.commit, example_files())
    git_backend.create_repository(selected, source.url, (source.commit,), bare=False)
    managed = fake_repository(source, git_backend, fs_root / "cache")
    custom_runtime = fs_root / "custom-runtime"

    schema = managed.materialize_question_schema(selected, runtime_root=custom_runtime)
    assert schema == custom_runtime / "src/schemas/schemas/infoQuestion.json"
    assert schema.read_bytes() == b"{}"
    assert not (managed.runtime_path / "src/schemas/schemas/infoQuestion.json").exists()
    assert git_backend.schema_reads == [(selected, source.commit)]
    assert git_backend.fetches == []
    assert not managed.cache_path.exists()


def test_concurrent_schema_requests_share_one_fetch(tmp_path: Path) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "e" * 40)
    git_backend = _StubGitBackend(schema_delay=0.05)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = repository.PrairieLearnRepository(
        source, cache_root=tmp_path / "cache", _git=git_backend
    )
    managed.materialize_runtime()

    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(
            pool.map(lambda _: managed.materialize_question_schema(), range(4))
        )

    assert paths == [paths[0]] * 4
    assert paths[0].read_bytes() == b"{}"
    assert git_backend.schema_reads == [(managed.cache_path, source.commit)]


def test_stalled_schema_fetch_does_not_block_cached_runtime(tmp_path: Path) -> None:
    started = Event()
    release = Event()

    class BlockingGit(_StubGitBackend):
        def read_question_schema(self, repository: Path, commit: str) -> bytes:
            started.set()
            if not release.wait(5):
                raise RuntimeError("timed out waiting for test release")
            return super().read_question_schema(repository, commit)

    source = PrairieLearnSource("https://example.test/upstream.git", "f" * 40)
    git_backend = BlockingGit()
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = repository.PrairieLearnRepository(
        source, cache_root=tmp_path / "cache", _git=git_backend
    )
    managed.materialize_runtime()

    with ThreadPoolExecutor(max_workers=2) as pool:
        schema_future = pool.submit(managed.materialize_question_schema)
        assert started.wait(2)
        try:
            runtime_future = pool.submit(managed.materialize_runtime)
            assert runtime_future.result(timeout=1).python_path.is_dir()
        finally:
            release.set()
        assert schema_future.result(timeout=2).read_bytes() == b"{}"


def test_persistent_runtime_reuse_ignores_read_only_bookkeeping(
    monkeypatch: pytest.MonkeyPatch,
    fs_root: Path,
    git_backend: _StubGitBackend,
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "b" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = fake_repository(source, git_backend, fs_root / "cache")
    first = managed.materialize_runtime()

    def unavailable(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise PermissionError("read-only cache")

    monkeypatch.setattr(repository.os, "utime", unavailable)
    monkeypatch.setattr(
        repository.PrairieLearnRepository, "_record_runtime_source", unavailable
    )
    monkeypatch.setattr(
        repository.PrairieLearnRepository, "_prune_stale_runtimes", unavailable
    )
    monkeypatch.setattr(
        repository.PrairieLearnRepository, "_prune_stale_repositories", unavailable
    )

    class ReadOnlyLock:
        def __enter__(self) -> None:
            raise PermissionError("read-only cache")

        def __exit__(self, *args: object) -> None:
            del args

    read_only = repository.PrairieLearnRepository(
        source,
        cache_root=fs_root / "cache",
        _git=git_backend,
        _lock_factory=lambda path, timeout: ReadOnlyLock(),
    )

    assert read_only.materialize_runtime() == first
    assert git_backend.runtime_archives == [(managed.cache_path, source.commit)]


def test_persistent_runtime_source_metadata_is_not_rewritten(
    monkeypatch: pytest.MonkeyPatch,
    fs_root: Path,
    git_backend: _StubGitBackend,
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "b" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = fake_repository(source, git_backend, fs_root / "cache")
    first = managed.materialize_runtime()

    monkeypatch.setattr(
        repository.tempfile,
        "NamedTemporaryFile",
        lambda *args, **kwargs: pytest.fail("existing metadata must not be rewritten"),
    )

    assert managed.materialize_runtime() == first


def test_persistent_runtime_reuses_an_explicit_local_source(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/fork.git", "c" * 40)
    selected = fs_root / "worktree"
    git_backend.register_revision(source.url, source.commit, example_files())
    git_backend.create_repository(selected, source.url, (source.commit,), bare=False)
    managed = fake_repository(source, git_backend, fs_root / "cache")

    first = managed.materialize_runtime(clone_path=selected)
    second = managed.materialize_runtime(clone_path=selected)

    assert first == second
    assert first.python_path == managed.runtime_path / "python"
    assert git_backend.runtime_archives == [(selected, source.commit)]
    assert git_backend.fetches == []
    assert repository._runtime_ready_commits(managed.runtime_path.parent) == {
        source.commit
    }


def test_persistent_runtime_prunes_stale_revisions(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "d" * 40)
    git_backend.register_revision(source.url, source.commit, example_files())
    managed = fake_repository(source, git_backend, fs_root / "cache")
    stale = managed.runtime_path.parent / ("e" * 40)
    recent = managed.runtime_path.parent / ("f" * 40)
    for path in (stale, recent):
        (path / "python").mkdir(parents=True)
        (path / "python/pyproject.toml").write_text("[project]\n")
        (path / "elements").mkdir()
    old = time.time() - repository._CACHE_MAX_AGE_SECONDS - 1
    os.utime(stale, (old, old))

    managed.materialize_runtime()

    assert not stale.exists()
    assert recent.is_dir()


def test_cache_use_prunes_stale_runtimes_from_other_sources(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    current_source = PrairieLearnSource("https://example.test/current.git", "1" * 40)
    stale_source = PrairieLearnSource("https://example.test/stale.git", "2" * 40)
    git_backend.register_revision(
        current_source.url, current_source.commit, example_files()
    )
    current = fake_repository(current_source, git_backend, fs_root / "cache")
    stale = fake_repository(stale_source, git_backend, fs_root / "cache").runtime_path
    (stale / "python").mkdir(parents=True)
    (stale / "python/pyproject.toml").write_text("[project]\n")
    (stale / "elements").mkdir()
    old = time.time() - repository._CACHE_MAX_AGE_SECONDS - 1
    os.utime(stale, (old, old))

    current.materialize_runtime()

    assert not stale.exists()


def test_cache_use_refreshes_and_prunes_bare_repositories(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    current_source = PrairieLearnSource("https://example.test/current.git", "3" * 40)
    stale_source = PrairieLearnSource("https://example.test/stale.git", "4" * 40)
    recent_source = PrairieLearnSource("https://example.test/recent.git", "5" * 40)
    cache_root = fs_root / "cache"
    current = fake_repository(current_source, git_backend, cache_root)
    stale = fake_repository(stale_source, git_backend, cache_root)
    recent = fake_repository(recent_source, git_backend, cache_root)
    for source, managed in (
        (current_source, current),
        (stale_source, stale),
        (recent_source, recent),
    ):
        git_backend.register_revision(source.url, source.commit, example_files())
        git_backend.create_repository(
            managed.cache_path, source.url, (source.commit,), bare=True
        )
    old = time.time() - repository._CACHE_MAX_AGE_SECONDS - 1
    os.utime(current.cache_path, (old, old))
    os.utime(stale.cache_path, (old, old))

    current.materialize_cached(fs_root / "elements")

    assert current.cache_path.stat().st_mtime > old
    assert not stale.cache_path.exists()
    assert recent.cache_path.is_dir()


def test_cache_pruning_skips_a_repository_locked_by_another_process(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    current_source = PrairieLearnSource("https://example.test/current.git", "6" * 40)
    stale_source = PrairieLearnSource("https://example.test/stale.git", "7" * 40)
    cache_root = fs_root / "cache"
    stale = fake_repository(stale_source, git_backend, cache_root)
    git_backend.register_revision(
        current_source.url, current_source.commit, example_files()
    )
    git_backend.create_repository(
        stale.cache_path, stale_source.url, (stale_source.commit,), bare=True
    )
    old = time.time() - repository._CACHE_MAX_AGE_SECONDS - 1
    os.utime(stale.cache_path, (old, old))
    stale_lock = stale.cache_path.with_name(f"{stale.cache_path.name}.lock")

    def locked(path: Path, timeout: float) -> nullcontext[None]:
        if path == stale_lock and timeout == 0:
            raise repository.Timeout(str(path))
        return nullcontext()

    current = repository.PrairieLearnRepository(
        current_source,
        cache_root=cache_root,
        _git=git_backend,
        _lock_factory=locked,
    )

    current.materialize_cached(fs_root / "elements")

    assert stale.cache_path.is_dir()


def test_local_runtime_override_never_fetches_or_marks_managed_cache(
    fs_root: Path, git_backend: _StubGitBackend
) -> None:
    source = PrairieLearnSource("https://example.test/fork.git", "9" * 40)
    selected = fs_root / "worktree"
    git_backend.register_revision(source.url, source.commit, example_files())
    git_backend.create_repository(selected, source.url, (source.commit,), bare=False)
    managed = fake_repository(source, git_backend, fs_root / "cache")

    runtime = managed.materialize_runtime(fs_root / "runtime", selected)

    assert runtime.elements_path.is_dir()
    assert git_backend.fetches == []
    assert repository._runtime_ready_commits(managed.runtime_path.parent) == frozenset()


def test_discovers_every_managed_source_without_network(
    monkeypatch: pytest.MonkeyPatch,
    fs_root: Path,
    git_backend: _StubGitBackend,
) -> None:
    cache_root = fs_root / "cache"
    sources = (
        PrairieLearnSource("https://example.test/first.git", "a" * 40),
        PrairieLearnSource("https://example.test/second.git", "b" * 40),
    )
    for source in sources:
        managed = fake_repository(source, git_backend, cache_root)
        git_backend.create_repository(
            managed.cache_path, source.url, (source.commit,), bare=True
        )
    first = fake_repository(sources[0], git_backend, cache_root)
    (first.runtime_path / "python").mkdir(parents=True)
    (first.runtime_path / "python/pyproject.toml").write_text("[project]\n")
    (first.runtime_path / "elements").mkdir()
    monkeypatch.setattr(repository, "_SubprocessGitBackend", lambda: git_backend)

    discovered = repository.discover_managed_caches(cache_root)

    assert sorted((item.url, item.commits) for item in discovered) == [
        (source.url, (source.commit,)) for source in sources
    ]
    by_url = {item.url: item for item in discovered}
    assert by_url[sources[0].url].runtime_ready == {sources[0].commit}
    assert by_url[sources[1].url].runtime_ready == frozenset()


def test_discovers_runtime_materialized_only_from_an_override(
    monkeypatch: pytest.MonkeyPatch,
    fs_root: Path,
    git_backend: _StubGitBackend,
) -> None:
    source = PrairieLearnSource("https://example.test/override.git", "3" * 40)
    selected = fs_root / "worktree"
    cache_root = fs_root / "cache"
    git_backend.register_revision(source.url, source.commit, example_files())
    git_backend.create_repository(selected, source.url, (source.commit,), bare=False)
    managed = fake_repository(source, git_backend, cache_root)
    managed.materialize_runtime(clone_path=selected)
    monkeypatch.setattr(repository, "_SubprocessGitBackend", lambda: git_backend)

    assert not managed.cache_path.exists()
    assert repository.discover_managed_caches(cache_root) == (
        repository.CachedPrairieLearnRepository(
            url=source.url,
            path=managed.cache_path,
            commits=(),
            runtime_ready=frozenset({source.commit}),
        ),
    )


def test_cache_discovery_warns_and_skips_invalid_entries(
    monkeypatch: pytest.MonkeyPatch,
    fs_root: Path,
    git_backend: _StubGitBackend,
) -> None:
    source = PrairieLearnSource("https://example.test/valid.git", "4" * 40)
    cache_root = fs_root / "cache"
    managed = fake_repository(source, git_backend, cache_root)
    git_backend.create_repository(
        managed.cache_path, source.url, (source.commit,), bare=True
    )
    (cache_root / "broken.git").mkdir()
    monkeypatch.setattr(repository, "_SubprocessGitBackend", lambda: git_backend)

    with pytest.warns(RuntimeWarning, match="Skipping invalid PrairieLearn cache"):
        discovered = repository.discover_managed_caches(cache_root)

    assert [item.url for item in discovered] == [source.url]


def test_clear_managed_cache_removes_repositories_and_runtimes(
    tmp_path: Path,
) -> None:
    cache_root = tmp_path / "cache"
    repository_cache = cache_root / "source.git"
    runtime_cache = cache_root / "runtimes" / "source" / ("a" * 40)
    repository_cache.mkdir(parents=True)
    runtime_cache.mkdir(parents=True)
    (repository_cache / "config").write_text("cached", encoding="utf-8")
    (runtime_cache / "pyproject.toml").write_text("cached", encoding="utf-8")

    assert repository.clear_managed_cache(cache_root) == cache_root

    assert not cache_root.exists()
    assert repository.clear_managed_cache(cache_root) == cache_root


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

    with pytest.raises(HarnessError, match="fetch that revision"):
        managed.materialize_clone(selected, fs_root / "elements")

    assert git_backend.fetches == []
