"""Record a concrete variant seed in a question's regression corpus."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _git_root(start: Path) -> Path:
    result = subprocess.run(
        ["git", "-C", os.fspath(start), "rev-parse", "--show-toplevel"],
        check=True,
        capture_output=True,
        text=True,
    )
    return Path(result.stdout.strip()).resolve()


def _variant_seed(value: str) -> int:
    if (
        not value.isascii()
        or not value.isdecimal()
        or (len(value) > 1 and value.startswith("0"))
    ):
        raise ValueError("must be an integer between 0 and 4294967295")
    seed = int(value)
    if seed >= 2**32:
        raise ValueError("must be an integer between 0 and 4294967295")
    return seed


def add_regression_seed(course_root: Path, question_path: Path, seed: int) -> bool:
    """Add *seed* atomically, returning whether the config changed."""

    root = course_root.resolve()
    question = question_path if question_path.is_absolute() else root / question_path
    question = question.resolve()
    questions_root = (root / "questions").resolve()
    try:
        question.relative_to(questions_root)
    except ValueError as exc:
        raise ValueError(
            f"QUESTION_PATH must be a directory beneath questions/: {question_path}"
        ) from exc
    if not question.is_dir():
        raise ValueError(f"Question directory does not exist: {question_path}")
    if not (question / "info.json").is_file():
        raise ValueError(f"Question directory has no info.json: {question_path}")

    config_path = question / ".question-e2e.json"
    if config_path.is_file():
        try:
            config: Any = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid E2E config {config_path}: {exc}") from exc
        if not isinstance(config, dict):
            raise ValueError(f"E2E config must contain a JSON object: {config_path}")
    else:
        config = {}

    raw_seeds = config.get("regression_seeds", [])
    if not isinstance(raw_seeds, list) or any(
        isinstance(item, bool) or not isinstance(item, int) for item in raw_seeds
    ):
        raise ValueError(
            f"regression_seeds must be an array of integers: {config_path}"
        )
    if seed in raw_seeds:
        return False

    config["regression_seeds"] = sorted({*raw_seeds, seed})
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=question,
            prefix=".question-e2e.json.tmp.",
            delete=False,
        ) as temporary:
            json.dump(config, temporary, indent=2)
            temporary.write("\n")
            temporary_path = Path(temporary.name)
        temporary_path.chmod(0o644)
        temporary_path.replace(config_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return True


def record_regression_seed(
    question_path: Path, variant_seed: str, *, course_root: Path | None = None
) -> tuple[bool, int, Path]:
    """Validate and record a CLI seed, returning change state and output path."""

    seed = _variant_seed(variant_seed)
    root = course_root.resolve() if course_root is not None else _git_root(Path.cwd())
    changed = add_regression_seed(root, question_path, seed)
    config_path = (
        question_path / ".question-e2e.json"
        if not question_path.is_absolute()
        else question_path.resolve() / ".question-e2e.json"
    )
    return changed, seed, config_path


def main(argv: Sequence[str] | None = None) -> int:
    """Compatibility wrapper around the unified Cyclopts application."""

    from .cli import main as cli_main

    return cli_main(["add-seed", *(sys.argv[1:] if argv is None else argv)])
