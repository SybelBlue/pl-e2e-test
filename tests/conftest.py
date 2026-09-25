"""Shared test fixtures."""

from pathlib import Path

import pytest
from pyfakefs.fake_filesystem import FakeFilesystem

from .stub_git import _StubGitBackend


@pytest.fixture
def fs_root(fs: FakeFilesystem) -> Path:
    root = Path("/project")
    fs.create_dir(root)
    return root


@pytest.fixture
def git_backend() -> _StubGitBackend:
    return _StubGitBackend()
