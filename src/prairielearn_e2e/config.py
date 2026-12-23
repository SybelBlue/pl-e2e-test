"""Load harness settings from the course's pyproject.toml."""

from __future__ import annotations

import os
import re
import stat
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomlkit
from tomlkit.exceptions import ParseError
from tomlkit.items import AbstractTable, InlineTable


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    element_solution_answer_selectors: tuple[str, ...] = ("pl-sketch",)
    non_gradable_answer_selectors: tuple[str, ...] = (
        'pl-sketch[read-only="true"]',
        'pl-sketch[read-only="1"]',
    )
    prairielearn_version: str = "latest"
    allowed_unregistered_elements: dict[str, str] = field(default_factory=dict)


DEFAULT_CONFIG = HarnessConfig()


def parse_allowed_unregistered_elements(value: object, context: str) -> dict[str, str]:
    """Validate exact element-tag exceptions and their explanations."""

    if not isinstance(value, dict):
        raise TypeError(f"{context} must be a table of element tags and reasons")
    result: dict[str, str] = {}
    for tag, reason in value.items():
        if (
            not isinstance(tag, str)
            or re.fullmatch(r"[a-z][a-z0-9._:-]*", tag) is None
            or "-" not in tag
        ):
            raise TypeError(f"{context} keys must be exact lowercase hyphenated tags")
        if not isinstance(reason, str) or not reason.strip():
            raise TypeError(f"{context}[{tag!r}] must be a non-empty reason")
        result[tag] = reason.strip()
    return result


def _config_path(
    path: str | Path | None = None, *, course_root: str | Path | None = None
) -> Path:
    return (
        Path(path)
        if path is not None
        else Path(course_root or Path.cwd()) / "pyproject.toml"
    )


def load_config(
    path: str | Path | None = None, *, course_root: str | Path | None = None
) -> HarnessConfig:
    """Read [tool.pl-e2e-test], preserving defaults for omitted settings.

    Without an explicit path, look for pyproject.toml in the course root.
    A missing implicit file is allowed; a missing explicit file is an error.
    """
    config_path = _config_path(path, course_root=course_root)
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
        allowed_unregistered_elements=parse_allowed_unregistered_elements(
            config.get("allowedUnregisteredElements", {}),
            "tool.pl-e2e-test.allowedUnregisteredElements",
        ),
        element_solution_answer_selectors=selectors(
            "elementSolutionSelectors", DEFAULT_CONFIG.element_solution_answer_selectors
        ),
        non_gradable_answer_selectors=selectors(
            "nonGradableSelectors", DEFAULT_CONFIG.non_gradable_answer_selectors
        ),
    )


def set_prairielearn_version(
    version: str,
    path: str | Path | None = None,
    *,
    course_root: str | Path | None = None,
) -> Path:
    """Set the configured PrairieLearn version in an existing TOML document."""

    config_path = _config_path(path, course_root=course_root)
    if config_path.is_symlink():
        config_path = config_path.resolve(strict=True)
    contents = config_path.read_text(encoding="utf-8")
    try:
        document = tomlkit.parse(contents)
    except ParseError as exc:
        raise ValueError(f"Unable to read {config_path}: invalid TOML: {exc}") from exc

    tool = document.get("tool")
    if tool is None:
        tool = tomlkit.table()
        document["tool"] = tool
    elif not isinstance(tool, AbstractTable):
        raise TypeError("tool must be a table")

    config = tool.get("pl-e2e-test")
    if config is None:
        config = (
            tomlkit.inline_table() if isinstance(tool, InlineTable) else tomlkit.table()
        )
        tool["pl-e2e-test"] = config
    elif not isinstance(config, AbstractTable):
        raise TypeError("tool.pl-e2e-test must be a table")
    config["prairielearnVersion"] = version

    rendered = tomlkit.dumps(document)
    mode = stat.S_IMODE(config_path.stat().st_mode)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=config_path.parent,
            prefix=f".{config_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(rendered)
        os.chmod(temporary_path, mode)
        os.replace(temporary_path, config_path)
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
    return config_path
