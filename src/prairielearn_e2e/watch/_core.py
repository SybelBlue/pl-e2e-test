"""Session baselines and comparisons for refactor watch mode."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import sqlite3
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..harness import RefactorSnapshot

_PREFORMATTED = re.compile(
    r"(<(pre|code|script|style|textarea)\b[^>]*>.*?</\2\s*>)",
    re.IGNORECASE | re.DOTALL,
)
_BETWEEN_TAGS = re.compile(r">\s+<")


def normalize_html(value: str, *, ignore_whitespace: bool) -> str:
    """Ignore indentation between tags while preserving preformatted contents."""

    if not ignore_whitespace:
        return value
    pieces: list[str] = []
    end = 0
    for match in _PREFORMATTED.finditer(value):
        pieces.append(_BETWEEN_TAGS.sub("><", value[end : match.start()]))
        pieces.append(match.group())
        end = match.end()
    pieces.append(_BETWEEN_TAGS.sub("><", value[end:]))
    return "".join(pieces)


@dataclass(frozen=True, slots=True)
class FieldValue:
    kind: str
    raw: str
    digest: str


@dataclass(frozen=True, slots=True)
class FieldDrift:
    field: str
    kind: str
    before: str
    after: str
    paths: tuple[str, ...] = ()

    def unified_diff(self) -> str:
        lines = difflib.unified_diff(
            self.before.splitlines(keepends=True),
            self.after.splitlines(keepends=True),
            fromfile=f"baseline/{self.field}",
            tofile=f"current/{self.field}",
        )
        rendered = "".join(
            line if line.endswith("\n") else line + "\n" for line in lines
        )
        if not rendered and self.before != self.after:
            return f"Final newline changed in {self.field}\n"
        return rendered


def _field(kind: str, value: Any, *, ignore_whitespace: bool) -> FieldValue:
    if kind == "data":
        raw = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        canonical = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
    else:
        raw = value if isinstance(value, str) else "<answer panel unavailable>"
        canonical = normalize_html(raw, ignore_whitespace=ignore_whitespace)
    return FieldValue(
        kind=kind,
        raw=raw,
        digest=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def snapshot_fields(
    snapshot: RefactorSnapshot, *, ignore_whitespace: bool
) -> dict[str, FieldValue]:
    values = {
        "generate.params": ("data", snapshot.generated_params),
        "generate.correct_answers": ("data", snapshot.generated_correct_answers),
        "prepare.params": ("data", snapshot.prepared_params),
        "prepare.correct_answers": ("data", snapshot.prepared_correct_answers),
        "panel.question": ("html", snapshot.question_html),
        "panel.answer": ("html", snapshot.answer_html),
    }
    return {
        name: _field(kind, value, ignore_whitespace=ignore_whitespace)
        for name, (kind, value) in values.items()
    }


def _json_paths(before: Any, after: Any, prefix: str = "") -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        paths = []
        for key in sorted(before.keys() | after.keys(), key=str):
            escaped = str(key).replace("~", "~0").replace("/", "~1")
            child = f"{prefix}/{escaped}"
            if key not in before or key not in after:
                paths.append(child)
            else:
                paths.extend(_json_paths(before[key], after[key], child))
        return paths
    if isinstance(before, list) and isinstance(after, list):
        paths = []
        for index in range(max(len(before), len(after))):
            child = f"{prefix}/{index}"
            if index >= len(before) or index >= len(after):
                paths.append(child)
            else:
                paths.extend(_json_paths(before[index], after[index], child))
        return paths
    return [prefix or "/"] if before != after else []


class BaselineStore:
    """Parent-owned, temporary store; full values are retained for diffs."""

    def __init__(self, path: Path) -> None:
        self.connection = sqlite3.connect(path)
        self.connection.execute(
            "CREATE TABLE baseline (qid TEXT, seed INTEGER, field TEXT, kind TEXT, "
            "digest TEXT, raw BLOB, PRIMARY KEY (qid, seed, field))"
        )

    def close(self) -> None:
        self.connection.close()

    def clear(self) -> None:
        self.connection.execute("DELETE FROM baseline")
        self.connection.commit()

    def has(self, qid: str, seed: int) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM baseline WHERE qid=? AND seed=? LIMIT 1", (qid, seed)
            ).fetchone()
            is not None
        )

    def compare(
        self, qid: str, seed: int, fields: dict[str, FieldValue]
    ) -> tuple[bool, tuple[FieldDrift, ...]]:
        rows = {
            field: (kind, digest)
            for field, kind, digest in self.connection.execute(
                "SELECT field, kind, digest FROM baseline WHERE qid=? AND seed=?",
                (qid, seed),
            )
        }
        if not rows:
            self.connection.executemany(
                "INSERT INTO baseline VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (
                        qid,
                        seed,
                        name,
                        value.kind,
                        value.digest,
                        zlib.compress(value.raw.encode("utf-8")),
                    )
                    for name, value in fields.items()
                ),
            )
            self.connection.commit()
            return True, ()
        drifts = []

        def previous_raw(name: str) -> str:
            row = self.connection.execute(
                "SELECT raw FROM baseline WHERE qid=? AND seed=? AND field=?",
                (qid, seed, name),
            ).fetchone()
            assert row is not None
            return zlib.decompress(row[0]).decode("utf-8")

        for name, current in fields.items():
            previous = rows.get(name)
            if previous is None:
                drifts.append(FieldDrift(name, current.kind, "", current.raw))
                continue
            kind, digest = previous
            if digest == current.digest:
                continue
            before = previous_raw(name)
            paths = (
                tuple(_json_paths(json.loads(before), json.loads(current.raw)))
                if kind == "data"
                else ()
            )
            drifts.append(FieldDrift(name, kind, before, current.raw, paths))
        for name, (kind, _) in rows.items():
            if name not in fields:
                drifts.append(FieldDrift(name, kind, previous_raw(name), ""))
        return False, tuple(sorted(drifts, key=lambda item: item.field))
