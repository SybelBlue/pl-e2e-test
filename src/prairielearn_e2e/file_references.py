"""File references made by PrairieLearn's built-in question elements."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import lxml.html
import prairielearn as pl


@dataclass(frozen=True, slots=True)
class FileReference:
    tag: str
    attribute: str
    filename: str
    context: str
    path: Path | None = None
    dynamic: bool = False


_SOURCE_ELEMENTS = frozenset(
    {
        "pl-code",
        "pl-excalidraw",
        "pl-file-editor",
        "pl-graph",
        "pl-rich-text-editor",
        "pl-xss-safe",
    }
)
_DYNAMIC_SUPPORTED_ELEMENTS = frozenset({"pl-figure", "pl-file-download"})
_CLIENT_DIRECTORIES = {
    "clientFilesQuestion": "client_files_question_path",
    "clientFilesCourse": "client_files_course_path",
}
_TEMPLATE_DIRECTORIES = {
    "question": "question_path",
    "clientFilesQuestion": "client_files_question_path",
    "clientFilesCourse": "client_files_course_path",
    "serverFilesCourse": "server_files_course_path",
    "courseExtensions": "course_extensions_path",
}
_EXCALIDRAW_DIRECTORIES = {
    ".": "question_path",
    "clientFilesQuestion": "client_files_question_path",
    "clientFilesCourse": "client_files_course_path",
    "serverFilesCourse": "server_files_course_path",
}
_CORE_CHILD_TAGS = {
    "pl-checkbox": {"pl-answer"},
    "pl-dropdown": {"pl-answer"},
    "pl-multiple-choice": {"pl-answer"},
    "pl-matching": {"pl-option", "pl-options", "pl-statement"},
    "pl-hidden-hints": {"pl-hint"},
    "pl-order-blocks": {"pl-answer", "pl-block-group", "pl-order-block"},
    "pl-overlay": {"pl-background", "pl-location"},
    "pl-sketch": {
        "pl-sketch-grade",
        "pl-sketch-initial",
        "pl-sketch-solution",
        "pl-sketch-tool",
    },
    "pl-template": {"pl-variable"},
    "pl-variable-output": {"pl-matrix-output", "pl-variable"},
    "pl-external-grader-variables": {"pl-variable"},
    "pl-drawing": {
        "pl-arc",
        "pl-arc-dimensions",
        "pl-arc-vector",
        "pl-axes",
        "pl-battery",
        "pl-capacitor",
        "pl-circle",
        "pl-clamped",
        "pl-coil",
        "pl-collar-rod",
        "pl-controlled-curved-line",
        "pl-controlled-line",
        "pl-controls",
        "pl-controls-group",
        "pl-coordinates",
        "pl-dimensions",
        "pl-distributed-load",
        "pl-double-headed-vector",
        "pl-drawing-answer",
        "pl-drawing-button",
        "pl-drawing-group",
        "pl-drawing-initial",
        "pl-fixed-pin",
        "pl-graph-line",
        "pl-inductor",
        "pl-line",
        "pl-paired-vector",
        "pl-point",
        "pl-polygon",
        "pl-pulley",
        "pl-rectangle",
        "pl-resistor",
        "pl-rod",
        "pl-roller",
        "pl-spring",
        "pl-switch",
        "pl-text",
        "pl-triangle",
        "pl-vector",
    },
}


def _core_name(tag: str, elements: Mapping[str, Any]) -> str | None:
    info = elements.get(tag)
    if isinstance(info, dict) and info.get("type") == "core":
        name = info.get("name")
        if isinstance(name, str):
            return name
    return None


def is_owned_child_tag(node: Any, elements: Mapping[str, Any]) -> bool:
    """Recognize built-in subelements only inside their owning core element."""

    ancestor = node.getparent()
    while ancestor is not None:
        if isinstance(ancestor.tag, str):
            owner = _core_name(ancestor.tag, elements)
            if owner is not None and node.tag in _CORE_CHILD_TAGS.get(owner, ()):
                return True
        ancestor = ancestor.getparent()
    return False


def is_visible_in_panel(node: Any, panel: str, elements: Mapping[str, Any]) -> bool:
    """Apply the built-in panel wrappers to a file-bearing descendant."""

    ancestor = node.getparent()
    while ancestor is not None:
        if isinstance(ancestor.tag, str):
            owner = _core_name(ancestor.tag, elements)
            if (
                owner
                in {
                    "pl-question-panel",
                    "pl-answer-panel",
                    "pl-submission-panel",
                }
                and owner != f"pl-{panel}-panel"
            ):
                return False
            if owner == "pl-hide-in-panel" and pl.get_boolean_attrib(
                ancestor, panel, False
            ):
                return False
        ancestor = ancestor.getparent()
    return True


def _nodes(html: str) -> list[Any]:
    return [
        node
        for fragment in lxml.html.fragments_fromstring(html)
        if not isinstance(fragment, str)
        for node in fragment.iter()
        if isinstance(node.tag, str)
    ]


def _source_path(
    name: str, node: Any, filename: str, options: Mapping[str, Any]
) -> Path:
    directory = node.get("directory")
    if name in _DYNAMIC_SUPPORTED_ELEMENTS:
        key = _CLIENT_DIRECTORIES.get(directory or "clientFilesQuestion")
        if key is None:
            raise ValueError(f"invalid {name} directory {directory!r}")
        base = Path(options[key])
    elif name == "pl-template":
        key = _TEMPLATE_DIRECTORIES.get(directory or "serverFilesCourse")
        if key is None:
            raise ValueError(f"invalid pl-template directory {directory!r}")
        base = Path(options[key])
    elif name == "pl-excalidraw":
        key = _EXCALIDRAW_DIRECTORIES.get(directory or ".")
        if key is None:
            raise ValueError(f"invalid pl-excalidraw directory {directory!r}")
        base = Path(options[key])
    elif name in {"pl-xss-safe", "pl-prairiedraw-figure"}:
        base = Path(options["question_path"])
    else:
        selected = directory or "."
        if selected == "serverFilesCourse":
            base = Path(options["server_files_course_path"])
        elif selected == "clientFilesCourse":
            base = Path(options["client_files_course_path"])
        else:
            base = Path(options["question_path"]) / selected
    return base / filename


def collect_file_references(
    html: str,
    context: str,
    elements: Mapping[str, Any],
    options: Mapping[str, Any],
) -> tuple[FileReference, ...]:
    """Collect source paths and generated files, preserving their HTML context."""

    references: list[FileReference] = []
    for node in _nodes(html):
        if context in {"question", "answer", "submission"} and not is_visible_in_panel(
            node, context, elements
        ):
            continue
        tag = node.tag
        name = _core_name(tag, elements)
        if name is None and tag == "pl-variable":
            parent = node.getparent()
            if parent is not None and _core_name(parent.tag, elements) == "pl-template":
                name = "pl-template"
        if name in _DYNAMIC_SUPPORTED_ELEMENTS:
            attribute = "file-name"
            filename = pl.get_string_attrib(node, attribute, "") or ""
            if pl.get_string_attrib(node, "type", "static").lower() == "dynamic":
                references.append(
                    FileReference(tag, attribute, filename, context, dynamic=True)
                )
                continue
        elif name in _SOURCE_ELEMENTS:
            attribute = "source-file-name"
            if not pl.has_attrib(node, attribute):
                continue
            filename = pl.get_string_attrib(node, attribute, "") or ""
        elif name == "pl-template":
            attribute = "file-name"
            if tag == "pl-variable" and not pl.has_attrib(node, attribute):
                continue
            filename = pl.get_string_attrib(node, attribute, "") or ""
        elif name == "pl-prairiedraw-figure":
            attribute = "script-name"
            filename = pl.get_string_attrib(node, attribute, "") or ""
        else:
            continue
        references.append(
            FileReference(
                tag,
                attribute,
                filename,
                context,
                _source_path(name, node, filename, options) if filename else None,
            )
        )
    return tuple(references)


def rendered_dynamic_filenames(html: str) -> set[str]:
    """Read generated-file URLs from rendered element output."""

    filenames: set[str] = set()
    for node in _nodes(html):
        for value in node.attrib.values():
            marker = "/generatedFilesQuestion/"
            if marker not in value:
                continue
            try:
                path = urlsplit(value).path
            except ValueError:
                continue
            if marker not in path:
                continue
            filename = path.split(marker, 1)[1]
            if filename.startswith(("variant/", "submission/")):
                filename = filename.split("/", 2)[-1]
            if filename:
                filenames.add(unquote(filename))
    return filenames
