"""Publish exactly the wheel and source archive for the current version."""

from __future__ import annotations

import os
import subprocess

from smoke_dist import artifacts, project_version


def main() -> None:
    subprocess.run(
        [
            os.environ.get("UV", "uv"),
            "publish",
            *(os.fspath(path) for path in artifacts(project_version())),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
