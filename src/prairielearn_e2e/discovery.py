from __future__ import annotations

import random
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .errors import HarnessError
from .metadata import load_json

type LifecycleMethod = Literal["generate", "prepare", "render", "grade"]

E2E_CONFIG_FILENAME = ".question-e2e.json"
LIFECYCLE_METHODS: frozenset[str] = frozenset(
    {
        "generate",
        "prepare",
        "render",
        "grade",
    }
)


@dataclass(frozen=True, slots=True)
class ExpectedError:
    """One acceptable exception signature for a lifecycle method."""

    reason: str
    exception_type: str | None = None
    match: str | None = None

    def matches(self, exception: Exception) -> bool:
        if self.exception_type is not None:
            exception_type = type(exception)
            qualified_type = (
                f"{exception_type.__module__}.{exception_type.__qualname__}"
            )
            return self.exception_type == qualified_type
        assert self.match is not None
        return re.search(self.match, str(exception)) is not None


@dataclass(frozen=True, slots=True)
class E2EConfig:
    """Question-local end-to-end test configuration."""

    skip_methods: dict[str, str]
    regression_seeds: tuple[int, ...]
    expected_errors: dict[str, tuple[ExpectedError, ...]] = field(default_factory=dict)
    ignore_answer_names: frozenset[str] = frozenset()


def load_e2e_config(config_path: Path) -> E2EConfig:
    """Load and validate a question-local E2E configuration file."""

    if not config_path.is_file():
        return E2EConfig(skip_methods={}, regression_seeds=(), expected_errors={})

    config = load_json(config_path)
    if not isinstance(config, dict):
        raise HarnessError(f"{config_path}: top-level JSON value must be an object")

    if unknown_keys := set(config) - {
        "expected_errors",
        "ignore_answer_names",
        "regression_seeds",
        "skip_methods",
    }:
        raise HarnessError(
            f"{config_path}: unknown keys: {', '.join(sorted(unknown_keys))}"
        )

    skip_methods = config.get("skip_methods", {})
    if not isinstance(skip_methods, dict):
        raise HarnessError(f"{config_path}: skip_methods must be an object")

    if unknown_methods := set(skip_methods) - LIFECYCLE_METHODS:
        raise HarnessError(
            f"{config_path}: unknown skip methods: {', '.join(sorted(unknown_methods))}"
        )

    validated_skip_methods: dict[str, str] = {}
    for method, reason in skip_methods.items():
        if not isinstance(reason, str) or not reason.strip():
            raise HarnessError(
                f"{config_path}: skip reason for {method!r} must be a non-empty string"
            )
        validated_skip_methods[method] = reason.strip()

    expected_errors = config.get("expected_errors", {})
    if not isinstance(expected_errors, dict):
        raise HarnessError(f"{config_path}: expected_errors must be an object")
    if unknown_methods := set(expected_errors) - LIFECYCLE_METHODS:
        raise HarnessError(
            f"{config_path}: unknown expected-error methods: "
            f"{', '.join(sorted(unknown_methods))}"
        )
    if conflicts := set(expected_errors) & set(validated_skip_methods):
        raise HarnessError(
            f"{config_path}: methods cannot be both skipped and expected to fail: "
            f"{', '.join(sorted(conflicts))}"
        )

    validated_expected_errors: dict[str, tuple[ExpectedError, ...]] = {}
    allowed_rule_keys = {"type", "match", "reason"}
    for method, rules in expected_errors.items():
        context = f"{config_path}: expected_errors[{method!r}]"
        if not isinstance(rules, list) or not rules:
            raise HarnessError(f"{context} must be a non-empty array")
        validated_rules: list[ExpectedError] = []
        for index, rule in enumerate(rules):
            rule_context = f"{context}[{index}]"
            if not isinstance(rule, dict):
                raise HarnessError(f"{rule_context} must be an object")
            if unknown_rule_keys := set(rule) - allowed_rule_keys:
                raise HarnessError(
                    f"{rule_context} has unknown keys: "
                    f"{', '.join(sorted(unknown_rule_keys))}"
                )
            if "reason" not in rule:
                raise HarnessError(f"{rule_context} is missing key: reason")
            has_type = "type" in rule
            has_match = "match" in rule
            if has_type == has_match:
                raise HarnessError(
                    f"{rule_context} must contain exactly one of type or match"
                )
            exception_type = rule.get("type")
            match = rule.get("match")
            reason = rule["reason"]
            if has_type:
                if not isinstance(exception_type, str):
                    raise HarnessError(
                        f"{rule_context}.type must be a fully qualified exception type"
                    )
                type_parts = exception_type.strip().split(".")
                if len(type_parts) < 2 or not all(
                    part.isidentifier() for part in type_parts
                ):
                    raise HarnessError(
                        f"{rule_context}.type must be a fully qualified exception type"
                    )
                exception_type = exception_type.strip()
            else:
                if not isinstance(match, str) or not match:
                    raise HarnessError(
                        f"{rule_context}.match must be a non-empty string"
                    )
                try:
                    re.compile(match)
                except re.error as exc:
                    raise HarnessError(
                        f"{rule_context}.match is not a valid regular expression: {exc}"
                    ) from exc
            if not isinstance(reason, str) or not reason.strip():
                raise HarnessError(f"{rule_context}.reason must be a non-empty string")
            validated_rules.append(
                ExpectedError(
                    reason=reason.strip(), exception_type=exception_type, match=match
                )
            )
        validated_expected_errors[method] = tuple(validated_rules)

    regression_seeds = config.get("regression_seeds", [])
    if not isinstance(regression_seeds, list):
        raise HarnessError(f"{config_path}: regression_seeds must be an array")

    validated_regression_seeds: list[int] = []
    seen_regression_seeds: set[int] = set()
    for index, seed in enumerate(regression_seeds):
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise HarnessError(
                f"{config_path}: regression_seeds[{index}] must be an integer"
            )
        if not 0 <= seed < 2**32:
            raise HarnessError(
                f"{config_path}: regression_seeds[{index}] must be between "
                f"0 and {2**32 - 1}"
            )
        if seed in seen_regression_seeds:
            raise HarnessError(
                f"{config_path}: regression_seeds contains duplicate seed {seed}"
            )
        validated_regression_seeds.append(seed)
        seen_regression_seeds.add(seed)

    ignore_answer_names = config.get("ignore_answer_names", [])
    if not isinstance(ignore_answer_names, list):
        raise HarnessError(f"{config_path}: ignore_answer_names must be an array")
    validated_ignore_answer_names: set[str] = set()
    for index, name in enumerate(ignore_answer_names):
        if not isinstance(name, str) or not name.strip():
            raise HarnessError(
                f"{config_path}: ignore_answer_names[{index}] must be a non-empty string"
            )
        validated_ignore_answer_names.add(name)

    return E2EConfig(
        skip_methods=validated_skip_methods,
        regression_seeds=tuple(validated_regression_seeds),
        expected_errors=validated_expected_errors,
        ignore_answer_names=frozenset(validated_ignore_answer_names),
    )


def load_e2e_skip_methods(config_path: Path) -> dict[str, str]:
    """Load method-specific E2E skips from a question-local config file."""

    return load_e2e_config(config_path).skip_methods


@dataclass(frozen=True, slots=True)
class QuestionCase:
    """A question directory discovered from an ``info.json`` file."""

    directory: Path
    course_root: Path

    @property
    def info_path(self) -> Path:
        return self.directory / "info.json"

    @property
    def qid(self) -> str:
        questions_root = self.course_root / "questions"
        try:
            return self.directory.relative_to(questions_root).as_posix()
        except ValueError:
            return self.directory.relative_to(self.course_root).as_posix()

    @property
    def e2e_config_path(self) -> Path:
        return self.directory / E2E_CONFIG_FILENAME

    def e2e_config(self) -> E2EConfig:
        return load_e2e_config(self.e2e_config_path)

    def e2e_skip_reason(self, method: LifecycleMethod) -> str | None:
        return self.e2e_config().skip_methods.get(method)

    def e2e_expected_errors(self, method: LifecycleMethod) -> tuple[ExpectedError, ...]:
        return self.e2e_config().expected_errors.get(method, ())

    def unvalidated_metadata(self) -> dict[str, Any]:
        value = load_json(self.info_path)
        return value if isinstance(value, dict) else {}

    def is_manual_grading(self) -> bool:
        """Whether question metadata configures manual-only grading."""

        return self.unvalidated_metadata().get("gradingMethod") == "Manual"


def variant_seeds(
    metadata: dict[str, Any],
    seed_count: int,
    fuzz_seed: int | None = None,
    *,
    regression_seeds: Sequence[int] = (),
) -> tuple[int, ...]:
    """Return saved regressions followed by generated variant seeds."""
    if seed_count < 1:
        raise ValueError("seed count must be at least 1")
    if seed_count > 2**32:
        raise ValueError("fuzz seed count cannot exceed 2**32")
    if metadata.get("singleVariant") is True:
        if any(seed != 0 for seed in regression_seeds):
            raise ValueError("singleVariant questions may only use regression seed 0")
        generated_seeds = (0,)
    elif fuzz_seed is None:
        generated_seeds = tuple(range(seed_count))
    else:
        generated_seeds = tuple(
            random.Random(fuzz_seed).sample(range(2**32), seed_count)
        )
    return tuple(dict.fromkeys((*regression_seeds, *generated_seeds)))


def _info_paths(input_path: Path) -> list[Path]:
    if input_path.is_file():
        if input_path.name != "info.json":
            raise ValueError(f"{input_path}: expected an info.json file")
        return [input_path]
    if not input_path.is_dir():
        raise ValueError(f"{input_path}: path does not exist")

    paths = list(input_path.rglob("info.json"))
    direct = input_path / "info.json"
    if direct.is_file() and direct not in paths:
        paths.append(direct)
    if not paths:
        raise ValueError(f"{input_path}: no info.json files found")
    return paths


def discover_questions(
    paths: Sequence[str | Path],
    course_root: str | Path,
) -> list[QuestionCase]:
    """Discover question directories beneath explicit files or directories."""

    root = Path(course_root).resolve()
    info_paths: set[Path] = set()
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_absolute():
            path = root / path
        info_paths.update(candidate.resolve() for candidate in _info_paths(path))

    return [
        QuestionCase(info_path.parent, root)
        for info_path in sorted(info_paths, key=lambda item: item.as_posix())
    ]
