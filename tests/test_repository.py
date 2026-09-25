from __future__ import annotations

import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from prairielearn_e2e import backend, repository
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.repository import PrairieLearnSource


class FakeDistribution:
    def __init__(self, direct_url: str | None) -> None:
        self.direct_url = direct_url

    def read_text(self, filename: str) -> str | None:
        assert filename == "direct_url.json"
        return self.direct_url


def git(*arguments: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def create_prairielearn_repository(
    root: Path, name: str
) -> tuple[Path, Path, PrairieLearnSource]:
    worktree = root / f"{name}-worktree"
    bare = root / f"{name}.git"
    worktree.mkdir()
    git("init", "--initial-branch=main", cwd=worktree)
    element = worktree / "apps" / "prairielearn" / "elements" / "pl-example"
    element.mkdir(parents=True)
    (element / "info.json").write_text(
        '{"controller":"pl-example.py"}', encoding="utf-8"
    )
    (element / "pl-example.py").write_text("VALUE = 1\n", encoding="utf-8")
    git("add", ".", cwd=worktree)
    git(
        "-c",
        "user.name=PrairieLearn E2E Tests",
        "-c",
        "user.email=e2e@example.invalid",
        "commit",
        "-m",
        f"Add {name} example element",
        cwd=worktree,
    )
    commit = git("rev-parse", "HEAD", cwd=worktree)
    git("clone", "--bare", str(worktree), str(bare), cwd=root)
    return worktree, bare, PrairieLearnSource(url=str(bare), commit=commit)


def use_test_cache(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(repository, "user_cache_path", lambda *args, **kwargs: root)


def test_installed_source_prefers_direct_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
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
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "prairielearn"\n'
        'source = { git = "https://example.test/upstream.git#'
        f"{'b' * 40}"
        '" }\n',
        encoding="utf-8",
    )

    assert repository.installed_prairielearn_source(tmp_path) == PrairieLearnSource(
        url="ssh://git@example.test/fork.git", commit=direct_commit
    )


def test_installed_source_falls_back_to_lock_and_cleans_uv_parameters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commit = "b" * 40
    monkeypatch.setattr(
        repository, "distribution", lambda name: FakeDistribution("not json")
    )
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "prairielearn"\n'
        'source = { git = "https://example.test/fork.git?token=value&rev=main'
        f"&subdirectory=apps%2Fprairielearn%2Fpython#{commit}"
        '" }\n',
        encoding="utf-8",
    )

    assert repository.installed_prairielearn_source(tmp_path) == PrairieLearnSource(
        url="https://example.test/fork.git?token=value", commit=commit
    )


@pytest.mark.parametrize("direct_url", [None, "not json", "{}"])
def test_installed_source_rejects_missing_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, direct_url: str | None
) -> None:
    monkeypatch.setattr(
        repository, "distribution", lambda name: FakeDistribution(direct_url)
    )

    with pytest.raises(HarnessError, match="Git source and revision"):
        repository.installed_prairielearn_source(tmp_path)


def test_managed_cache_fetches_and_reuses_exact_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, _, source = create_prairielearn_repository(tmp_path, "upstream")
    cache_root = tmp_path / "cache"
    use_test_cache(monkeypatch, cache_root)

    first = repository.materialize_cached_elements(source, tmp_path / "first")
    cache = repository.prairielearn_cache_path(source)

    assert (first / "pl-example" / "pl-example.py").read_text() == "VALUE = 1\n"
    assert git("rev-parse", "--is-bare-repository", cwd=cache) == "true"
    assert (
        git(
            "rev-parse",
            f"refs/prairielearn-e2e/commits/{source.commit}",
            cwd=cache,
        )
        == source.commit
    )

    monkeypatch.setattr(
        repository,
        "_fetch_commit",
        lambda *args, **kwargs: pytest.fail("a cached commit must not be fetched"),
    )
    second = repository.materialize_cached_elements(source, tmp_path / "second")
    assert (second / "pl-example" / "info.json").is_file()


def test_cache_paths_are_isolated_by_source_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_test_cache(monkeypatch, tmp_path / "cache")
    commit = "c" * 40

    assert repository.prairielearn_cache_path(
        PrairieLearnSource("https://example.test/first.git", commit)
    ) != repository.prairielearn_cache_path(
        PrairieLearnSource("https://example.test/second.git", commit)
    )


def test_failed_cache_initialization_is_atomic_and_actionable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_test_cache(monkeypatch, tmp_path / "cache")
    source = PrairieLearnSource(str(tmp_path / "missing.git"), "d" * 40)
    cache = repository.prairielearn_cache_path(source)

    with pytest.raises(HarnessError) as error:
        repository.materialize_cached_elements(source, tmp_path / "elements")

    message = str(error.value)
    assert source.url in message
    assert source.commit in message
    assert str(cache) in message
    assert "--prairielearn-path" in message
    assert not cache.exists()
    assert list(cache.parent.glob(f".{cache.stem}-*")) == []


def test_invalid_existing_cache_is_not_deleted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_test_cache(monkeypatch, tmp_path / "cache")
    source = PrairieLearnSource("https://example.test/upstream.git", "e" * 40)
    cache = repository.prairielearn_cache_path(source)
    cache.mkdir(parents=True)
    marker = cache / "keep"
    marker.write_text("user data", encoding="utf-8")

    with pytest.raises(HarnessError, match="remove it and retry"):
        repository.materialize_cached_elements(source, tmp_path / "elements")

    assert marker.read_text() == "user data"


def test_managed_cache_serializes_repository_operations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_test_cache(monkeypatch, tmp_path / "cache")
    source = PrairieLearnSource("https://example.test/upstream.git", "f" * 40)
    active = 0
    maximum_active = 0
    state_lock = threading.Lock()
    start = threading.Barrier(3)

    monkeypatch.setattr(repository, "_ensure_cached_commit", lambda *args: None)

    def record_archive(
        cache: Path,
        selected: PrairieLearnSource,
        destination: Path,
        *,
        managed_cache: bool = False,
    ) -> Path:
        nonlocal active, maximum_active
        assert selected == source
        assert managed_cache
        with state_lock:
            active += 1
            maximum_active = max(maximum_active, active)
        time.sleep(0.05)
        with state_lock:
            active -= 1
        return destination

    monkeypatch.setattr(repository, "_archive_elements", record_archive)

    def materialize(index: int) -> Path:
        start.wait()
        return repository.materialize_cached_elements(
            source, tmp_path / f"elements-{index}"
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(materialize, index) for index in range(2)]
        start.wait()
        assert [future.result() for future in futures] == [
            tmp_path / "elements-0",
            tmp_path / "elements-1",
        ]

    assert maximum_active == 1


def test_managed_cache_reports_lock_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_test_cache(monkeypatch, tmp_path / "cache")
    source = PrairieLearnSource("https://example.test/upstream.git", "1" * 40)

    class TimingOutLock:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> None:
            raise repository.Timeout("cache.lock")

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(repository, "FileLock", TimingOutLock)

    with pytest.raises(HarnessError, match="Timed out after 120 seconds"):
        repository.materialize_cached_elements(source, tmp_path / "elements")


def test_managed_cache_archive_failure_suggests_repository_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_test_cache(monkeypatch, tmp_path / "cache")
    source = PrairieLearnSource("https://example.test/upstream.git", "3" * 40)
    monkeypatch.setattr(repository, "_ensure_cached_commit", lambda *args: None)
    monkeypatch.setattr(
        repository,
        "_run_git",
        lambda *args, **kwargs: (_ for _ in ()).throw(HarnessError("network failed")),
    )

    with pytest.raises(HarnessError) as error:
        repository.materialize_cached_elements(source, tmp_path / "elements")

    assert source.url in str(error.value)
    assert source.commit in str(error.value)
    assert "--prairielearn-path" in str(error.value)


def test_backend_uses_managed_cache_without_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = PrairieLearnSource("https://example.test/upstream.git", "2" * 40)
    elements = tmp_path / "cached-elements"
    element = elements / "pl-example"
    element.mkdir(parents=True)
    (element / "info.json").write_text(
        '{"controller":"pl-example.py"}', encoding="utf-8"
    )
    calls: list[tuple[PrairieLearnSource, Path]] = []
    monkeypatch.setattr(backend, "installed_prairielearn_source", lambda root: source)

    def materialize(selected: PrairieLearnSource, destination: Path) -> Path:
        calls.append((selected, destination))
        return elements

    monkeypatch.setattr(backend, "materialize_cached_elements", materialize)

    result = backend.PrairieLearnBackend.from_environment(
        tmp_path, tmp_path / "materialized"
    )

    assert result.commit == source.commit
    assert calls == [(source, tmp_path / "materialized")]


@pytest.mark.parametrize("use_bare_repository", [False, True])
def test_explicit_repository_accepts_worktrees_and_bare_repositories(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    use_bare_repository: bool,
) -> None:
    worktree, bare, source = create_prairielearn_repository(tmp_path, "override")
    selected = bare if use_bare_repository else worktree
    refs_before = git("for-each-ref", "--format=%(refname):%(objectname)", cwd=selected)
    monkeypatch.setattr(backend, "installed_prairielearn_source", lambda root: source)

    result = backend.PrairieLearnBackend.from_environment(
        tmp_path,
        tmp_path / "materialized",
        selected,
    )

    assert result.commit == source.commit
    assert "pl-example" in result.elements
    assert (
        git("for-each-ref", "--format=%(refname):%(objectname)", cwd=selected)
        == refs_before
    )


def test_explicit_repository_missing_commit_fails_without_fetch(
    tmp_path: Path,
) -> None:
    _, _, source = create_prairielearn_repository(tmp_path, "installed")
    other_worktree, _, _ = create_prairielearn_repository(tmp_path, "other")
    refs_before = git(
        "for-each-ref", "--format=%(refname):%(objectname)", cwd=other_worktree
    )

    with pytest.raises(HarnessError, match="authoritative and will not be fetched"):
        repository.materialize_clone_elements(
            other_worktree, source, tmp_path / "elements"
        )

    assert (
        git("for-each-ref", "--format=%(refname):%(objectname)", cwd=other_worktree)
        == refs_before
    )
