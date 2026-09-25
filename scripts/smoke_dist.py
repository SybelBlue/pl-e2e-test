"""Install and import each distribution artifact without resolving dependencies."""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_NAME = "pl-e2e-test"
IMPORT_NAME = "prairielearn_e2e"


def project_version() -> str:
    result = subprocess.run(
        [os.environ.get("UV", "uv"), "version", "--short"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def artifacts(version: str) -> list[Path]:
    normalized = version.replace("-", "_")
    expected = [
        Path("dist") / f"pl_e2e_test-{normalized}-py3-none-any.whl",
        Path("dist") / f"pl_e2e_test-{normalized}.tar.gz",
    ]
    missing = [path for path in expected if not path.is_file()]
    if missing:
        raise SystemExit(
            "Missing distribution artifacts: " + ", ".join(map(os.fspath, missing))
        )
    return expected


def smoke(artifact: Path, version: str) -> None:
    with tempfile.TemporaryDirectory(prefix="pl-e2e-test-smoke-") as temporary:
        target = Path(temporary) / "site"
        subprocess.run(
            [
                os.environ.get("UV", "uv"),
                "pip",
                "install",
                "--python",
                sys.executable,
                "--target",
                os.fspath(target),
                "--no-deps",
                os.fspath(artifact),
            ],
            check=True,
        )
        sys.path.insert(0, os.fspath(target))
        try:
            importlib.invalidate_caches()
            module = importlib.import_module(IMPORT_NAME)
            installed_version = importlib.metadata.version(PROJECT_NAME)
            if module.__version__ != version or installed_version != version:
                raise RuntimeError(
                    f"{artifact}: expected version {version}, got "
                    f"{module.__version__}/{installed_version}"
                )
        finally:
            sys.path.remove(os.fspath(target))
            for name in tuple(sys.modules):
                if name == IMPORT_NAME or name.startswith(f"{IMPORT_NAME}."):
                    del sys.modules[name]


def main() -> None:
    version = project_version()
    for artifact in artifacts(version):
        smoke(artifact, version)
        print(f"Smoke-tested {artifact}")


if __name__ == "__main__":
    main()
