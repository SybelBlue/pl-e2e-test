from __future__ import annotations

import io
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, cast

from prairielearn.internal import question_phases
from prairielearn.internal.question_phases import ElementInfo, RenderContext

from .contract import Phase, snapshot, validate_mutations, validate_serializable
from .errors import HarnessError
from .metadata import load_json
from .repository import (
    installed_prairielearn_source,
    materialize_cached_elements,
    materialize_clone_elements,
)


def _load_elements(root: Path, element_type: str) -> dict[str, ElementInfo]:
    result: dict[str, ElementInfo] = {}
    if not root.is_dir():
        return result
    for directory in sorted(root.iterdir()):
        info_path = directory / "info.json"
        if not directory.is_dir() or not info_path.is_file():
            continue
        raw = load_json(info_path)
        if not isinstance(raw, dict) or not isinstance(raw.get("controller"), str):
            raise HarnessError(f"{info_path}: element info must declare a controller")
        info = cast(
            ElementInfo,
            {
                "name": directory.name,
                "controller": raw["controller"],
                "type": element_type,
            },
        )
        result[directory.name] = info
        if element_type == "core":
            result[directory.name.replace("-", "_")] = info
            for alias in raw.get("additionalNames", []):
                if not isinstance(alias, str):
                    raise HarnessError(
                        f"{info_path}: additionalNames must contain strings"
                    )
                result[alias] = info
                result[alias.replace("-", "_")] = info
    return result


def _load_extensions(course_root: Path) -> dict[str, dict[str, dict[Any, Any]]]:
    result: dict[str, dict[str, dict[Any, Any]]] = {}
    root = course_root / "elementExtensions"
    if not root.is_dir():
        return result
    for info_path in sorted(root.glob("*/*/info.json")):
        raw = load_json(info_path)
        if not isinstance(raw, dict) or not isinstance(raw.get("controller"), str):
            raise HarnessError(f"{info_path}: extension info must declare a controller")
        element_name = info_path.parent.parent.name
        extension_name = info_path.parent.name
        result.setdefault(element_name, {})[extension_name] = {
            "name": extension_name,
            "directory": str(info_path.parent),
            **raw,
        }
    return result


class PrairieLearnBackend:
    """Real PrairieLearn Python element phases backed by a pinned clone archive."""

    def __init__(
        self,
        *,
        course_root: Path,
        core_elements_path: Path,
        commit: str,
    ) -> None:
        self.course_root = course_root.resolve()
        self.core_elements_path = core_elements_path.resolve()
        self.commit = commit
        core = _load_elements(self.core_elements_path, "core")
        course = _load_elements(self.course_root / "elements", "course")
        self.elements = {**core, **course}
        self.element_extensions = _load_extensions(self.course_root)
        question_phases.CORE_ELEMENTS_PATH = self.core_elements_path

    @classmethod
    def from_clone(
        cls,
        clone_path: str | Path,
        course_root: str | Path,
        materialize_root: str | Path,
    ) -> PrairieLearnBackend:
        root = Path(course_root).resolve()
        destination = Path(materialize_root).resolve()
        source = installed_prairielearn_source(root)
        elements = materialize_clone_elements(clone_path, source, destination)
        return cls(course_root=root, core_elements_path=elements, commit=source.commit)

    @classmethod
    def from_environment(
        cls,
        course_root: str | Path,
        materialize_root: str | Path,
        prairielearn_path: str | Path | None = None,
    ) -> PrairieLearnBackend:
        """Build a backend from an override repository or the managed cache."""

        if prairielearn_path is not None:
            return cls.from_clone(prairielearn_path, course_root, materialize_root)
        root = Path(course_root).resolve()
        destination = Path(materialize_root).resolve()
        source = installed_prairielearn_source(root)
        elements = materialize_cached_elements(source, destination)
        return cls(course_root=root, core_elements_path=elements, commit=source.commit)

    def context(self, html: str) -> RenderContext:
        return {
            "html": html,
            "elements": self.elements,
            "element_extensions": self.element_extensions,
            "course_path": str(self.course_root),
        }

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        before = snapshot(data, phase)
        old_cwd = Path.cwd()
        old_path = sys.path.copy()
        stdout = io.StringIO()
        stderr = io.StringIO()
        try:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result, processed = question_phases.process(
                    phase, data, self.context(html)
                )
        finally:
            os.chdir(old_cwd)
            sys.path[:] = old_path
        output = stdout.getvalue() + stderr.getvalue()
        if output:
            raise HarnessError(
                f"{phase}: PrairieLearn element emitted unexpected console output: {output!r}"
            )
        validate_mutations(before, data, phase)
        validate_serializable(data, phase)
        return result, processed

    def unresolved_elements(self, html: str) -> set[str]:
        from lxml import html as lxml_html

        fragments = lxml_html.fragments_fromstring(html)
        registered = set(self.elements)
        return {
            node.tag
            for fragment in fragments
            if not isinstance(fragment, str)
            for node in fragment.iter()
            if isinstance(node.tag, str) and node.tag in registered
        }
