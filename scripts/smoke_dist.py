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
            distribution = importlib.metadata.distribution(PROJECT_NAME)
            installed_version = distribution.version
            if module.__version__ != version or installed_version != version:
                raise RuntimeError(
                    f"{artifact}: expected version {version}, got "
                    f"{module.__version__}/{installed_version}"
                )
            if not callable(module.run_parallel):
                raise TypeError(f"{artifact}: missing run_parallel API")
            help_result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    IMPORT_NAME,
                    "parallel",
                    "run",
                    "--help",
                ],
                cwd=temporary,
                env={**os.environ, "PYTHONPATH": os.fspath(target)},
                capture_output=True,
                text=True,
                check=True,
            )
            if "--shard-count" not in help_result.stdout:
                raise RuntimeError(f"{artifact}: missing parallel command")
            version_result = subprocess.run(
                [sys.executable, "-m", IMPORT_NAME, "--version"],
                cwd=temporary,
                env={**os.environ, "PYTHONPATH": os.fspath(target)},
                capture_output=True,
                text=True,
                check=True,
            )
            if version_result.stdout.strip() != f"{PROJECT_NAME} {version}":
                raise RuntimeError(f"{artifact}: incorrect CLI version output")
            console_scripts = {
                entry_point.name: entry_point.value
                for entry_point in distribution.entry_points
                if entry_point.group == "console_scripts"
            }
            expected_cli = "prairielearn_e2e.cli:main"
            if console_scripts.get("pl-e2e-test") != expected_cli:
                raise RuntimeError(f"{artifact}: missing pl-e2e-test console script")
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
