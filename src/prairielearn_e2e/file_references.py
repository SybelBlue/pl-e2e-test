"""File URLs produced by the selected PrairieLearn runtime."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import lxml.html


@dataclass(frozen=True, slots=True)
class StaticFileURL:
    url: str
    path: Path


def _attribute_values(html: str) -> tuple[str, ...]:
    return tuple(
        value
        for fragment in lxml.html.fragments_fromstring(html)
        if not isinstance(fragment, str)
        for node in fragment.iter()
        if isinstance(node.tag, str)
        for value in node.attrib.values()
    )


def introduced_file_urls(expanded: str, rendered: str) -> tuple[str, ...]:
    """Return attribute values added by rendering, retaining duplicate URLs."""

    original = Counter(_attribute_values(expanded))
    introduced: list[str] = []
    for value in _attribute_values(rendered):
        if original[value]:
            original[value] -= 1
        else:
            introduced.append(value)
    return tuple(introduced)


def generated_filename(url: str, prefix: str) -> str | None:
    """Decode a generated-file URL, including an empty filename."""

    root = prefix.rstrip("/")
    if root not in url:
        return None
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    if path.endswith(root):
        return ""
    marker = root + "/"
    if marker not in path:
        return None
    return unquote(path.split(marker, 1)[1])


def introduced_generated_filenames(
    expanded: str, rendered: str, options: Mapping[str, Any]
) -> tuple[str, ...]:
    prefix = str(options["client_files_question_dynamic_url"])
    return tuple(
        filename
        for value in introduced_file_urls(expanded, rendered)
        if (filename := generated_filename(value, prefix)) is not None
    )


def introduced_static_files(
    expanded: str, rendered: str, options: Mapping[str, Any]
) -> tuple[StaticFileURL, ...]:
    """Map local client-file URLs introduced by rendering to filesystem paths."""

    roots = (
        ("client_files_question_url", "client_files_question_path"),
        ("client_files_course_url", "client_files_course_path"),
    )
    references: list[StaticFileURL] = []
    for value in introduced_file_urls(expanded, rendered):
        try:
            parsed = urlsplit(value)
        except ValueError:
            continue
        if parsed.netloc:
            continue
        for url_key, path_key in roots:
            prefix = str(options[url_key]).rstrip("/") + "/"
            if not parsed.path.startswith(prefix):
                continue
            base = Path(options[path_key]).resolve()
            filename = unquote(parsed.path.removeprefix(prefix))
            references.append(StaticFileURL(value, (base / filename).resolve()))
            break
    return tuple(references)
