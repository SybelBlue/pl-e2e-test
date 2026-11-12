"""Load harness settings from the course's pyproject.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    element_solution_answer_selectors: tuple[str, ...] = ("pl-sketch",)
    non_gradable_answer_selectors: tuple[str, ...] = (
        'pl-sketch[read-only="true"]',
        'pl-sketch[read-only="1"]',
    )
    prairielearn_version: str = "latest"


DEFAULT_CONFIG = HarnessConfig()


def load_config(
    path: str | Path | None = None, *, course_root: str | Path | None = None
) -> HarnessConfig:
    """Read [tool.pl-e2e-test], preserving defaults for omitted settings.

    Without an explicit path, look for pyproject.toml in the course root.
    A missing implicit file is allowed; a missing explicit file is an error.
    """
    config_path = (
        Path(path)
        if path is not None
        else Path(course_root or Path.cwd()) / "pyproject.toml"
    )
    try:
        with config_path.open("rb") as config_file:
            document = tomllib.load(config_file)
    except FileNotFoundError:
        if path is not None:
            raise
        return DEFAULT_CONFIG
    tool = document.get("tool", {})
    if not isinstance(tool, dict):
        raise TypeError("tool must be a table")
    config = tool.get("pl-e2e-test", {})
    if not isinstance(config, dict):
        raise TypeError("tool.pl-e2e-test must be a table")

    def selectors(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        if key not in config:
            return default
        values = config[key]
        if not isinstance(values, list) or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise TypeError(
                f"tool.pl-e2e-test.{key} must be an array of non-empty strings"
            )
        return tuple(values)

    prairielearn_version = config.get(
        "prairielearnVersion", DEFAULT_CONFIG.prairielearn_version
    )
    if not isinstance(prairielearn_version, str) or not prairielearn_version.strip():
        raise TypeError(
            "tool.pl-e2e-test.prairielearnVersion must be a non-empty string"
        )

    return HarnessConfig(
        prairielearn_version=prairielearn_version.strip(),
        element_solution_answer_selectors=selectors(
            "elementSolutionSelectors", DEFAULT_CONFIG.element_solution_answer_selectors
        ),
        non_gradable_answer_selectors=selectors(
            "nonGradableSelectors", DEFAULT_CONFIG.non_gradable_answer_selectors
        ),
    )
