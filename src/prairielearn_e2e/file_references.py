"""File URLs produced by the selected PrairieLearn runtime."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import lxml.html

_URL_WHITESPACE = " \t\n\f\r"


@dataclass(frozen=True, slots=True)
class StaticFileURL:
    url: str
    path: Path
    root: Path


def _url_values(html: str) -> tuple[str, ...]:
    """Read browser URL attributes, leaving embedded CSS and metadata alone."""

    values: list[str] = []
    for fragment in lxml.html.fragments_fromstring(html):
        if isinstance(fragment, str):
            continue
        for node in fragment.iter():
            if not isinstance(node.tag, str):
                continue
            attributes = ("src", "href", "poster")
            if node.tag == "object":
                attributes += ("data",)
            for attribute in attributes:
                if value := node.get(attribute):
                    values.append(value.strip(_URL_WHITESPACE))
    return tuple(values)


def generated_filename(url: str, prefix: str) -> str | None:
    """Decode a generated-file URL, including an empty filename."""

    try:
        parsed = urlsplit(url.strip(_URL_WHITESPACE))
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    root = prefix.rstrip("/")
    if parsed.path == root or parsed.path == root + "/":
        return ""
    marker = root + "/"
    if not parsed.path.startswith(marker):
        return None
    return unquote(parsed.path.removeprefix(marker))


def rendered_generated_filenames(
    rendered: str, options: Mapping[str, Any]
) -> tuple[str, ...]:
    prefix = str(options["client_files_question_dynamic_url"])
    return tuple(
        filename
        for value in _url_values(rendered)
        if (filename := generated_filename(value, prefix)) is not None
    )


def rendered_static_files(
    rendered: str, options: Mapping[str, Any]
) -> tuple[StaticFileURL, ...]:
    """Map rendered local client-file URLs to their permitted directories."""

    roots = (
        ("client_files_question_url", "client_files_question_path"),
        ("client_files_course_url", "client_files_course_path"),
    )
    references: list[StaticFileURL] = []
    for value in _url_values(rendered):
        try:
            parsed = urlsplit(value)
        except ValueError:
            continue
        if parsed.scheme or parsed.netloc:
            continue
        for url_key, path_key in roots:
            prefix = str(options[url_key]).rstrip("/") + "/"
            if not parsed.path.startswith(prefix):
                continue
            root = Path(options[path_key]).resolve()
            filename = unquote(parsed.path.removeprefix(prefix))
            if not filename:
                break
            references.append(StaticFileURL(value, (root / filename).resolve(), root))
            break
    return tuple(references)
