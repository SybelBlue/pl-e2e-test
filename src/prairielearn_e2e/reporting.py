"""Shard report recording, validation, merging, and JUnit output."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import warnings as warnings_module
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest
from _pytest._io import TerminalWriter
from _pytest.config import create_terminal_writer
from rich.progress import BarColumn, Progress, TaskID, TaskProgressColumn, TextColumn
from rich.text import Text

from ._git import _FULL_COMMIT
from .discovery import LIFECYCLE_METHODS
from .expected_errors import ExpectedErrorAudit, ExpectedErrorGroup
from .runtime import PrairieLearnIdentity
from .sharding import Shard
from .ui import CliContext

REPORT_SCHEMA_VERSION = 3
REPORT_GLOB = "*.pl-e2e-report.json"
SOURCE_LOCATION_ATTR = "_prairielearn_e2e_source_location"
OUTCOME_SUBTYPE_ATTR = "_prairielearn_e2e_outcome_subtype"
MANUAL_OUTCOME_SUBTYPE = "manual"


class ReportError(ValueError):
    """A shard report cannot be safely merged."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def collection_fingerprint(nodeids: Sequence[str]) -> str:
    """Return a stable fingerprint for an ordered pytest collection."""

    digest = hashlib.sha256()
    for nodeid in nodeids:
        digest.update(nodeid.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def serialize_pytest_report(
    report: pytest.TestReport | pytest.CollectReport,
) -> dict[str, Any]:
    raw_longrepr = report.longrepr
    longrepr = None if raw_longrepr is None else str(raw_longrepr)
    serialized: dict[str, Any] = {
        "nodeid": report.nodeid,
        "outcome": report.outcome,
        "longrepr": longrepr,
        "sections": [list(section) for section in report.sections],
    }
    when = getattr(report, "when", None)
    if when is not None:
        serialized["when"] = when
    duration = getattr(report, "duration", None)
    if duration is not None:
        serialized["duration"] = duration
    wasxfail = getattr(report, "wasxfail", None)
    if wasxfail is not None:
        serialized["wasxfail"] = str(wasxfail)
    elif report.outcome == "skipped":
        reason = raw_longrepr
        if isinstance(reason, tuple) and len(reason) == 3:
            reason = reason[2]
        normalized_reason = str(reason or "skipped").removeprefix("Skipped: ").strip()
        serialized["skip_reason"] = normalized_reason or "skipped"
    outcome_subtype = getattr(report, OUTCOME_SUBTYPE_ATTR, None)
    if outcome_subtype is not None:
        serialized["outcome_subtype"] = outcome_subtype
    source_location = getattr(report, SOURCE_LOCATION_ATTR, None)
    if isinstance(source_location, SourceLocation):
        serialized["source_location"] = source_location.payload()
    return serialized


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            json.dump(value, temporary, indent=2, sort_keys=True)
            temporary.write("\n")
        os.replace(temporary_name, path)
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except FileNotFoundError:
                pass


@dataclass(slots=True)
class ShardReportRecorder:
    """Mutable pytest-session state used to create one shard report."""

    path: Path
    shard: Shard
    fuzz_seed: int | None
    prairielearn: PrairieLearnIdentity
    started_at: str = field(default_factory=_now)
    started_monotonic: float = field(default_factory=time.monotonic)
    full_nodeids: list[str] = field(default_factory=list)
    selected_nodeids: list[str] = field(default_factory=list)
    fingerprint: str = ""
    reports: list[dict[str, Any]] = field(default_factory=list)
    collection_errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    internal_errors: list[str] = field(default_factory=list)
    interrupted: list[str] = field(default_factory=list)
    intentionally_empty: bool = False
    expected_error_audit: ExpectedErrorAudit = field(default_factory=ExpectedErrorAudit)

    def set_collection(
        self, full_nodeids: Sequence[str], selected_nodeids: Sequence[str]
    ) -> None:
        self.full_nodeids = list(full_nodeids)
        self.selected_nodeids = list(selected_nodeids)
        self.fingerprint = collection_fingerprint(self.full_nodeids)
        self.intentionally_empty = bool(self.full_nodeids) and not self.selected_nodeids

    def payload(self, exit_status: int) -> dict[str, Any]:
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "producer": {
                "name": "pl-e2e-test",
                "version": version("pl-e2e-test"),
                "pytest_version": pytest.__version__,
            },
            "prairielearn": self.prairielearn.payload(),
            "shard": {"index": self.shard.index, "count": self.shard.count},
            "suite": {
                "fingerprint": self.fingerprint,
                "full_nodeids": self.full_nodeids,
                "selected_nodeids": self.selected_nodeids,
            },
            "fuzz_seed": self.fuzz_seed,
            "started_at": self.started_at,
            "finished_at": _now(),
            "duration": time.monotonic() - self.started_monotonic,
            "exit_status": exit_status,
            "reports": self.reports,
            "collection_errors": self.collection_errors,
            "warnings": self.warnings,
            "internal_errors": self.internal_errors,
            "interrupted": self.interrupted,
            "expected_error_audit": self.expected_error_audit.payload(),
        }

    def write(self, exit_status: int) -> None:
        _atomic_json(self.path, self.payload(exit_status))


def write_empty_shard_report(
    path: Path,
    shard: Shard,
    *,
    prairielearn: PrairieLearnIdentity,
    fuzz_seed: int | None = None,
) -> None:
    """Write a successful report for a diff run that selected no questions."""

    recorder = ShardReportRecorder(
        path=path,
        shard=shard,
        fuzz_seed=fuzz_seed,
        prairielearn=prairielearn,
    )
    recorder.set_collection((), ())
    recorder.write(0)


@dataclass(frozen=True, slots=True)
class SourceLocation:
    """Course source associated with one PrairieLearn lifecycle result."""

    path: str
    seed: int
    line: int | None = None
    method: str | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "line": self.line,
            "method": self.method,
            "seed": self.seed,
        }


@dataclass(frozen=True, slots=True)
class ItemResult:
    nodeid: str
    outcome: str
    duration: float
    detail: str
    sections: tuple[tuple[str, str], ...]
    reason: str | None = None
    source_location: SourceLocation | None = None
    outcome_subtype: str | None = None


def _expect_dict(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportError(f"{context} must be a JSON object")
    return value


def _expect_list(value: Any, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise ReportError(f"{context} must be a JSON array")
    return value


def _expect_int(value: Any, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReportError(f"{context} must be an integer")
    return value


def _load_report(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReportError(f"unable to read {path}: {exc}") from exc
    report = _expect_dict(raw, os.fspath(path))
    schema_version = report.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version != REPORT_SCHEMA_VERSION
    ):
        raise ReportError(f"{path}: unsupported report schema {schema_version!r}")
    report["_path"] = os.fspath(path)
    return report


def _report_paths(inputs: Sequence[Path]) -> list[Path]:
    paths: set[Path] = set()
    for input_path in inputs:
        if input_path.is_dir():
            paths.update(path.resolve() for path in input_path.glob(REPORT_GLOB))
        elif input_path.is_file():
            paths.add(input_path.resolve())
        else:
            raise ReportError(f"report input does not exist: {input_path}")
    if not paths:
        raise ReportError("no shard reports found")
    return sorted(paths, key=lambda path: path.as_posix())


def _string_list(value: Any, context: str) -> list[str]:
    values = _expect_list(value, context)
    if not all(isinstance(item, str) for item in values):
        raise ReportError(f"{context} must contain only strings")
    return values


def _prairielearn_identity(value: Any, context: str) -> tuple[str, str, str]:
    identity = _expect_dict(value, context)
    url = identity.get("url")
    selector = identity.get("selector")
    commit = identity.get("commit")
    if (
        not isinstance(url, str)
        or not url
        or not isinstance(selector, str)
        or not selector
        or not isinstance(commit, str)
        or _FULL_COMMIT.fullmatch(commit) is None
    ):
        raise ReportError(f"{context} metadata is invalid")
    return url, selector, commit.lower()


def _validate_reports(reports: Sequence[dict[str, Any]]) -> list[str]:
    first = reports[0]
    first_shard = _expect_dict(first.get("shard"), "shard")
    count = _expect_int(first_shard.get("count"), "shard.count")
    if count < 1:
        raise ReportError("shard.count must be at least 1")
    first_suite = _expect_dict(first.get("suite"), "suite")
    full_nodeids = _string_list(first_suite.get("full_nodeids"), "suite.full_nodeids")
    if len(full_nodeids) != len(set(full_nodeids)):
        raise ReportError("suite.full_nodeids contains duplicates")
    fingerprint = first_suite.get("fingerprint")
    if not isinstance(fingerprint, str) or fingerprint != collection_fingerprint(
        full_nodeids
    ):
        raise ReportError("suite fingerprint does not match full_nodeids")

    producer = _expect_dict(first.get("producer"), "producer")
    if producer.get("name") != "pl-e2e-test" or not all(
        isinstance(producer.get(key), str) for key in ("version", "pytest_version")
    ):
        raise ReportError("producer metadata is invalid")
    producer_identity = (producer.get("version"), producer.get("pytest_version"))
    prairielearn_identity = _prairielearn_identity(
        first.get("prairielearn"), "prairielearn"
    )
    prairielearn_source_revision = (
        prairielearn_identity[0],
        prairielearn_identity[2],
    )
    fuzz_seed = first.get("fuzz_seed")
    if fuzz_seed is not None and (
        isinstance(fuzz_seed, bool) or not isinstance(fuzz_seed, int)
    ):
        raise ReportError("fuzz_seed must be an integer or null")
    by_index: dict[int, dict[str, Any]] = {}
    selected: set[str] = set()
    for report in reports:
        path = report.get("_path", "report")
        shard = _expect_dict(report.get("shard"), f"{path}: shard")
        index = _expect_int(shard.get("index"), f"{path}: shard.index")
        report_count = _expect_int(shard.get("count"), f"{path}: shard.count")
        if report_count != count:
            raise ReportError(f"{path}: shard count does not match other reports")
        if not 1 <= index <= count:
            raise ReportError(f"{path}: shard index {index} is out of range")
        if index in by_index:
            raise ReportError(f"duplicate report for shard {index}/{count}")
        by_index[index] = report

        suite = _expect_dict(report.get("suite"), f"{path}: suite")
        if suite.get("fingerprint") != fingerprint:
            raise ReportError(f"{path}: collection fingerprint does not match")
        if (
            _string_list(suite.get("full_nodeids"), f"{path}: suite.full_nodeids")
            != full_nodeids
        ):
            raise ReportError(f"{path}: full collection does not match")
        report_producer = _expect_dict(report.get("producer"), f"{path}: producer")
        if (
            report_producer.get("version"),
            report_producer.get("pytest_version"),
        ) != producer_identity:
            raise ReportError(f"{path}: producer versions do not match")
        report_prairielearn = _prairielearn_identity(
            report.get("prairielearn"), f"{path}: prairielearn"
        )
        if (
            report_prairielearn[0],
            report_prairielearn[2],
        ) != prairielearn_source_revision:
            raise ReportError(f"{path}: PrairieLearn revisions do not match")
        if report.get("fuzz_seed") != fuzz_seed:
            raise ReportError(f"{path}: fuzz seed does not match")

        selected_nodeids = _string_list(
            suite.get("selected_nodeids"), f"{path}: suite.selected_nodeids"
        )
        if len(selected_nodeids) != len(set(selected_nodeids)):
            raise ReportError(f"{path}: selected_nodeids contains duplicates")
        duplicates = selected.intersection(selected_nodeids)
        if duplicates:
            raise ReportError(f"{path}: duplicate selected test {min(duplicates)}")
        unknown = set(selected_nodeids).difference(full_nodeids)
        if unknown:
            raise ReportError(f"{path}: selected test is absent from full collection")
        selected.update(selected_nodeids)

    missing_indices = sorted(set(range(1, count + 1)).difference(by_index))
    if missing_indices:
        raise ReportError(
            "missing shard reports: "
            + ", ".join(f"{index}/{count}" for index in missing_indices)
        )
    if len(reports) != count:
        raise ReportError(f"expected {count} shard reports, found {len(reports)}")
    if selected != set(full_nodeids):
        missing = set(full_nodeids).difference(selected)
        raise ReportError(
            f"reports do not select the full suite; missing {len(missing)} tests"
        )
    return full_nodeids


def _phases_by_nodeid(
    reports: Sequence[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    phases: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for report in reports:
        path = report.get("_path", "report")
        suite = _expect_dict(report.get("suite"), f"{path}: suite")
        selected = set(
            _string_list(
                suite.get("selected_nodeids"), f"{path}: suite.selected_nodeids"
            )
        )
        for phase in _expect_list(report.get("reports"), f"{path}: reports"):
            phase_dict = _expect_dict(phase, f"{path}: report entry")
            nodeid = phase_dict.get("nodeid")
            if not isinstance(nodeid, str):
                raise ReportError(f"{path}: report nodeid must be a string")
            if nodeid not in selected:
                raise ReportError(f"{path}: result for unselected test {nodeid}")
            phases[nodeid].append(phase_dict)
    for nodeid, node_phases in phases.items():
        whens = [phase.get("when") for phase in node_phases]
        if len(whens) != len(set(whens)):
            raise ReportError(f"duplicate test phase for {nodeid}")
    return phases


def _expected_error_audit(
    reports: Sequence[dict[str, Any]],
) -> tuple[ExpectedErrorGroup, ...]:
    required: dict[str, ExpectedErrorGroup] = {}
    matched: set[str] = set()
    for report in reports:
        path = report.get("_path", "report")
        audit = _expect_dict(
            report.get("expected_error_audit"), f"{path}: expected_error_audit"
        )
        if set(audit) != {"required", "matched"}:
            raise ReportError(f"{path}: expected_error_audit is invalid")
        report_required: set[str] = set()
        for index, raw_group in enumerate(
            _expect_list(
                audit.get("required"), f"{path}: expected_error_audit.required"
            )
        ):
            context = f"{path}: expected_error_audit.required[{index}]"
            group = _expect_dict(raw_group, context)
            if set(group) != {"id", "question", "method", "config_path"} or not all(
                isinstance(group.get(key), str) and group[key]
                for key in ("id", "question", "method", "config_path")
            ):
                raise ReportError(f"{context} is invalid")
            descriptor = ExpectedErrorGroup(
                group["id"], group["question"], group["method"], group["config_path"]
            )
            if descriptor.group_id != f"{descriptor.question}::{descriptor.method}":
                raise ReportError(f"{context} id does not match question and method")
            if descriptor.method not in LIFECYCLE_METHODS:
                raise ReportError(f"{context} method is invalid")
            existing = required.setdefault(descriptor.group_id, descriptor)
            if existing != descriptor:
                raise ReportError(
                    f"{path}: conflicting expected-error group {descriptor.group_id!r}"
                )
            if descriptor.group_id in report_required:
                raise ReportError(
                    f"{path}: duplicate expected-error group {descriptor.group_id!r}"
                )
            report_required.add(descriptor.group_id)
        matched_values = _string_list(
            audit.get("matched"), f"{path}: expected_error_audit.matched"
        )
        if len(matched_values) != len(set(matched_values)):
            raise ReportError(
                f"{path}: expected_error_audit.matched contains duplicates"
            )
        report_matched = set(matched_values)
        if unknown := report_matched - report_required:
            raise ReportError(
                f"{path}: matched unknown expected-error group {min(unknown)!r}"
            )
        matched.update(report_matched)
    return tuple(required[group_id] for group_id in sorted(set(required) - matched))


def _sections(phases: Iterable[dict[str, Any]]) -> tuple[tuple[str, str], ...]:
    result: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for phase in phases:
        for section in _expect_list(phase.get("sections", []), "report sections"):
            if (
                isinstance(section, list)
                and len(section) == 2
                and all(isinstance(value, str) for value in section)
            ):
                value = (section[0], section[1])
                if value not in seen:
                    result.append(value)
                    seen.add(value)
    return tuple(result)


def _source_location(phase: dict[str, Any] | None) -> SourceLocation | None:
    if phase is None or "source_location" not in phase:
        return None
    raw = _expect_dict(phase["source_location"], "report source_location")
    if set(raw) != {"path", "line", "method", "seed"}:
        raise ReportError("report source_location is invalid")
    path = raw["path"]
    line = raw["line"]
    method = raw["method"]
    seed = raw["seed"]
    if not isinstance(path, str) or not path:
        raise ReportError("report source_location.path must be a nonempty string")
    if line is not None and (
        isinstance(line, bool) or not isinstance(line, int) or line < 1
    ):
        raise ReportError(
            "report source_location.line must be a positive integer or null"
        )
    if method is not None and (not isinstance(method, str) or not method):
        raise ReportError(
            "report source_location.method must be a nonempty string or null"
        )
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ReportError("report source_location.seed must be an integer")
    return SourceLocation(path=path, line=line, method=method, seed=seed)


def _first_source_location(
    phases: Iterable[dict[str, Any] | None],
) -> SourceLocation | None:
    return next(
        (
            location
            for phase in phases
            if (location := _source_location(phase)) is not None
        ),
        None,
    )


def _validate_outcome_metadata(phase: dict[str, Any]) -> None:
    subtype = phase.get("outcome_subtype")
    if subtype is not None and (
        subtype != MANUAL_OUTCOME_SUBTYPE
        or phase.get("outcome") != "skipped"
        or phase.get("wasxfail") is not None
    ):
        raise ReportError("report outcome_subtype is invalid")
    if "skip_reason" in phase and (
        not isinstance(phase["skip_reason"], str)
        or phase.get("outcome") != "skipped"
        or phase.get("wasxfail") is not None
    ):
        raise ReportError("report skip_reason is invalid")


def _item_result(nodeid: str, phases: Sequence[dict[str, Any]]) -> ItemResult:
    for phase in phases:
        _validate_outcome_metadata(phase)
    by_when = {
        phase.get("when"): phase
        for phase in phases
        if phase.get("when") in {"setup", "call", "teardown"}
    }
    duration = sum(
        float(phase.get("duration", 0.0))
        for phase in phases
        if isinstance(phase.get("duration", 0.0), int | float)
    )
    sections = _sections(phases)
    setup = by_when.get("setup")
    call = by_when.get("call")
    teardown = by_when.get("teardown")
    failed_phases = [
        phase
        for phase in (setup, call, teardown)
        if phase is not None and phase.get("outcome") == "failed"
    ]
    if failed_phases:
        outcome = (
            "error"
            if any(phase.get("when") != "call" for phase in failed_phases)
            else "failed"
        )
        return ItemResult(
            nodeid,
            outcome,
            duration,
            "\n\n".join(
                str(phase.get("longrepr") or "test failed") for phase in failed_phases
            ),
            sections,
            source_location=_first_source_location(failed_phases),
        )
    skipped_phase = next(
        (
            phase
            for phase in (setup, call)
            if phase is not None and phase.get("outcome") == "skipped"
        ),
        None,
    )
    if skipped_phase is not None:
        wasxfail = skipped_phase.get("wasxfail")
        outcome = "xfailed" if wasxfail is not None else "skipped"
        reason = str(
            wasxfail
            or skipped_phase.get("skip_reason")
            or skipped_phase.get("longrepr")
            or "skipped"
        )
        return ItemResult(
            nodeid,
            outcome,
            duration,
            "",
            sections,
            reason,
            _source_location(skipped_phase),
            skipped_phase.get("outcome_subtype"),
        )
    if (
        setup is None
        or setup.get("outcome") != "passed"
        or call is None
        or teardown is None
    ):
        return ItemResult(
            nodeid,
            "error",
            duration,
            "test did not complete all setup, call, and teardown phases",
            sections,
            source_location=_first_source_location((call, setup, teardown)),
        )
    if call.get("wasxfail") is not None:
        return ItemResult(
            nodeid,
            "xpassed",
            duration,
            "",
            sections,
            str(call["wasxfail"]),
            _source_location(call),
        )
    return ItemResult(
        nodeid,
        "passed",
        duration,
        "",
        sections,
        source_location=_source_location(call),
    )


def _session_errors(
    reports: Sequence[dict[str, Any]], item_results: dict[str, ItemResult]
) -> list[ItemResult]:
    errors: list[ItemResult] = []
    for report in reports:
        shard = _expect_dict(report.get("shard"), "shard")
        label = f"shard-{shard.get('index')}-of-{shard.get('count')}"
        details: list[str] = []
        for collection_error in _expect_list(
            report.get("collection_errors", []), "collection_errors"
        ):
            item = _expect_dict(collection_error, "collection error")
            details.append(str(item.get("longrepr") or "collection failed"))
        details.extend(
            str(value)
            for value in _expect_list(
                report.get("internal_errors", []), "internal_errors"
            )
        )
        details.extend(
            str(value)
            for value in _expect_list(report.get("interrupted", []), "interrupted")
        )
        exit_status = _expect_int(report.get("exit_status"), "exit_status")
        suite = _expect_dict(report.get("suite"), "suite")
        selected_nodeids = _string_list(
            suite.get("selected_nodeids"), "suite.selected_nodeids"
        )
        test_failure_explains_exit = any(
            item_results[nodeid].outcome in {"failed", "error"}
            for nodeid in selected_nodeids
        )
        if exit_status != 0 and not details and not test_failure_explains_exit:
            details.append(f"pytest exited with status {exit_status}")
        if details:
            errors.append(
                ItemResult(
                    nodeid=f"prairielearn_e2e::{label}",
                    outcome="error",
                    duration=0.0,
                    detail="\n\n".join(details),
                    sections=(),
                )
            )
    return errors


def _summary(results: Sequence[ItemResult]) -> str:
    counts = Counter(_display_outcome(result) for result in results)
    order = (
        "failed",
        "error",
        "passed",
        "skipped",
        "manual",
        "xfailed",
        "xpassed",
    )
    parts = [f"{counts[name]} {name}" for name in order if counts[name]]
    return ", ".join(parts) if parts else "no tests ran"


def _display_outcome(result: ItemResult) -> str:
    if result.outcome == "skipped" and result.outcome_subtype == MANUAL_OUTCOME_SUBTYPE:
        return MANUAL_OUTCOME_SUBTYPE
    return result.outcome


def _noteworthy(result: ItemResult) -> bool:
    return result.outcome in {"failed", "error", "skipped", "xfailed", "xpassed"} and (
        result.outcome_subtype != MANUAL_OUTCOME_SUBTYPE
    )


def _result_label(result: ItemResult) -> str:
    location = result.source_location
    if location is None:
        return result.nodeid
    pointer = location.path
    if location.line is not None:
        pointer += f":{location.line}"
    if location.method is not None:
        pointer += f" — {location.method}"
    return f"{pointer} [seed={location.seed}]"


def _print_terminal(
    results: Sequence[ItemResult],
    warnings: Sequence[str],
    *,
    context: CliContext | None = None,
    verbose_results: bool = True,
) -> None:
    ui = context or CliContext()
    if ui.verbose == 1 and verbose_results:
        grouped: dict[str, list[str]] = defaultdict(list)
        for result in results:
            grouped[_variant_label(result.nodeid)].append(_display_outcome(result))
        for label, outcomes in grouped.items():
            outcome = next(
                (
                    name
                    for name in (
                        "error",
                        "failed",
                        "xpassed",
                        "xfailed",
                        "skipped",
                        "manual",
                    )
                    if name in outcomes
                ),
                "passed",
            )
            ui.out.print(
                Text.assemble((outcome.upper(), _outcome_style(outcome)), f" {label}")
            )
    for result in results:
        failed = result.outcome in {"failed", "error"}
        if failed:
            ui.out.rule(
                Text.assemble(
                    (result.outcome.upper(), "bold red"), f" {_result_label(result)}"
                )
            )
            if result.detail:
                ui.out.print(result.detail, markup=False, emoji=False, soft_wrap=True)
        elif ui.verbose < 2:
            continue
        elif verbose_results:
            display_outcome = _display_outcome(result)
            ui.out.print(
                Text.assemble(
                    (display_outcome.upper(), _outcome_style(display_outcome)),
                    f" {_result_label(result)}",
                ),
                soft_wrap=True,
            )
        for heading, content in result.sections:
            ui.out.rule(heading)
            ui.out.print(content, markup=False, emoji=False, soft_wrap=True)
    if warnings and ui.quiet == 0:
        ui.out.rule(Text("warnings summary", style="bold yellow"))
        for warning in warnings:
            ui.out.print(warning, markup=False, emoji=False, soft_wrap=True)
    noteworthy = [result for result in results if _noteworthy(result)]
    if noteworthy and ui.quiet < 2:
        ui.out.rule("short test summary info")
        for result in noteworthy:
            display_outcome = _display_outcome(result)
            style = (
                "bold red" if result.outcome in {"failed", "error"} else "bold yellow"
            )
            reason = (
                f" — {result.reason}"
                if result.outcome == "skipped" and result.reason
                else ""
            )
            ui.out.print(
                Text.assemble(
                    (f"{display_outcome.upper():8}", style),
                    f" {_result_label(result)}",
                    reason,
                ),
                soft_wrap=True,
            )
    duration = sum(result.duration for result in results)
    if ui.quiet < 2:
        failed = any(result.outcome in {"failed", "error"} for result in results)
        ui.out.print(
            Text(
                f"{_summary(results)}; combined test time: {duration:.2f}s",
                style="bold red" if failed else "bold green",
            ),
            soft_wrap=True,
        )


_LIFECYCLE_NODEID = re.compile(
    r"::test_question_(?:"
    + "|".join(sorted(LIFECYCLE_METHODS))
    + r")\[(?P<variant>.*)\]$"
)


def _variant_label(nodeid: str) -> str:
    match = _LIFECYCLE_NODEID.search(nodeid)
    return match.group("variant") if match is not None else nodeid


class _TerminalReporterAdapter:
    """Retain pytest's terminal APIs while suppressing its built-in presentation."""

    def __init__(self, reporter: Any, file: Any) -> None:
        self._reporter = reporter
        reporter._tw = create_terminal_writer(reporter.config, file)
        reporter.hasmarkup = reporter._tw.hasmarkup

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reporter, name)

    def _silently(self, name: str, *args: object) -> Any:
        writer = self._reporter._tw
        self._reporter._tw = TerminalWriter(file=io.StringIO())
        try:
            return getattr(self._reporter, name)(*args)
        finally:
            self._reporter._tw = writer

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        self._silently("pytest_sessionstart", session)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        self._silently("pytest_collectreport", report)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if session.config.getoption("collectonly"):
            self._reporter.pytest_collection_finish(session)
        else:
            self._silently("pytest_collection_finish", session)

    def pytest_deselected(self, items: Sequence[pytest.Item]) -> None:
        self._reporter.pytest_deselected(items)

    def pytest_warning_recorded(
        self, warning_message: warnings_module.WarningMessage, nodeid: str
    ) -> None:
        self._reporter.pytest_warning_recorded(warning_message, nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self._silently("pytest_runtest_logreport", report)

    @pytest.hookimpl(wrapper=True)
    def pytest_sessionfinish(
        self, session: pytest.Session, exitstatus: int | pytest.ExitCode
    ) -> Any:
        result = yield
        if not self._reporter.no_summary:
            session.config.hook.pytest_terminal_summary(
                terminalreporter=self,
                exitstatus=exitstatus,
                config=session.config,
            )
        return result


class NativeReporter:
    """Collect pytest events and render the pl-e2e-test terminal interface."""

    def __init__(self, context: CliContext) -> None:
        self.context = context
        self.nodeids: list[str] = []
        self.nodeid_set: set[str] = set()
        self.phases_by_nodeid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.collection_errors: list[dict[str, Any]] = []
        self.warning_messages: list[str] = []
        self.internal_errors: list[str] = []
        self.interrupted: list[str] = []
        self.completed: set[str] = set()
        self.outcome_counts: Counter[str] = Counter()
        self.variant_totals: Counter[str] = Counter()
        self.variant_completed: Counter[str] = Counter()
        self.variant_outcomes: dict[str, Counter[str]] = defaultdict(Counter)
        self.progress: Progress | None = None
        self.progress_task: TaskID | None = None

    @pytest.hookimpl(trylast=True)
    def pytest_configure(self, config: pytest.Config) -> None:
        terminal = config.pluginmanager.get_plugin("terminalreporter")
        if terminal is not None:
            config.pluginmanager.unregister(terminal)
            config.pluginmanager.register(
                _TerminalReporterAdapter(terminal, self.context.out.file),
                "terminalreporter",
            )

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.nodeids = [item.nodeid for item in session.items]
        self.nodeid_set = set(self.nodeids)
        self.variant_totals.update(_variant_label(nodeid) for nodeid in self.nodeids)
        from .pytest_plugin import pytest_report_header

        try:
            header = pytest_report_header(session.config)
        except ValueError:
            header = None
        if header:
            lines = header.splitlines()
            if not self.context.verbose:
                lines = [
                    line
                    for line in lines
                    if line.startswith(("E2E fuzz seed:", "Replay with:"))
                ]
            if lines:
                self.context.out.print("\n".join(lines), style="dim", markup=False)
        if self.context.quiet:
            return
        total = len(self.nodeids)
        if self.context.out.is_terminal:
            self.progress = Progress(
                TextColumn("{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                console=self.context.out,
            )
            self.progress.start()
            self.progress_task = self.progress.add_task(
                self._progress_description(), total=total
            )
        else:
            noun = "test" if total == 1 else "tests"
            self.context.out.print(f"Running {total} {noun}", markup=False)

    def _progress_description(self) -> str:
        counts = " ".join(
            f"{self.outcome_counts[name]} {name}"
            for name in (
                "failed",
                "error",
                "passed",
                "skipped",
                "manual",
                "xfailed",
                "xpassed",
            )
            if self.outcome_counts[name]
        )
        completed = len(self.completed)
        total = len(self.nodeids)
        return f"Tests {completed}/{total}" + (f" — {counts}" if counts else "")

    def _complete(self, nodeid: str) -> None:
        if nodeid in self.completed:
            return
        self.completed.add(nodeid)
        phases = self.phases_by_nodeid[nodeid]
        result = _item_result(nodeid, phases)
        display_outcome = _display_outcome(result)
        self.outcome_counts[display_outcome] += 1
        label = _variant_label(nodeid)
        self.variant_completed[label] += 1
        self.variant_outcomes[label][display_outcome] += 1
        if self.progress is not None and self.progress_task is not None:
            self.progress.update(
                self.progress_task,
                description=self._progress_description(),
                completed=len(self.completed),
            )
        if self.context.verbose >= 2:
            self.context.out.print(
                Text.assemble(
                    (display_outcome.upper(), _outcome_style(display_outcome)),
                    f" {_result_label(result)}",
                ),
                soft_wrap=True,
            )
        elif (
            self.context.verbose == 1
            and self.variant_completed[label] == self.variant_totals[label]
        ):
            outcomes = self.variant_outcomes[label]
            outcome = next(
                (
                    name
                    for name in (
                        "error",
                        "failed",
                        "xpassed",
                        "xfailed",
                        "skipped",
                        "manual",
                    )
                    if name in outcomes
                ),
                "passed",
            )
            self.context.out.print(
                Text.assemble((outcome.upper(), _outcome_style(outcome)), f" {label}")
            )

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.phases_by_nodeid[report.nodeid].append(serialize_pytest_report(report))
        new_node = report.nodeid not in self.nodeid_set
        if new_node:
            self.nodeids.append(report.nodeid)
            self.nodeid_set.add(report.nodeid)
            self.variant_totals[_variant_label(report.nodeid)] += 1
            if self.progress is not None and self.progress_task is not None:
                self.progress.update(self.progress_task, total=len(self.nodeids))
        if report.when == "teardown" or new_node:
            self._complete(report.nodeid)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.collection_errors.append(serialize_pytest_report(report))

    def pytest_warning_recorded(
        self,
        warning_message: warnings_module.WarningMessage,
        when: str,
        nodeid: str,
        location: tuple[str, int, str] | None,
    ) -> None:
        del when, nodeid, location
        self.warning_messages.append(str(warning_message.message))

    def pytest_internalerror(self, excrepr: object, excinfo: object) -> None:
        del excinfo
        self.internal_errors.append(str(excrepr))

    def pytest_keyboard_interrupt(self, excinfo: object) -> None:
        self.interrupted.append(str(excinfo))

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if self.progress is not None:
            if self.progress_task is not None:
                self.progress.update(
                    self.progress_task,
                    description=self._progress_description(),
                    completed=len(self.completed),
                )
            self.progress.stop()
        ordered = list(self.nodeids)
        results = [
            _item_result(nodeid, self.phases_by_nodeid.get(nodeid, ()))
            for nodeid in ordered
        ]
        session_report: dict[str, Any] = {
            "shard": {"index": 1, "count": 1},
            "suite": {"selected_nodeids": ordered},
            "collection_errors": self.collection_errors,
            "internal_errors": self.internal_errors,
            "interrupted": self.interrupted,
            "exit_status": (
                0
                if session.exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED
                else int(session.exitstatus)
            ),
        }
        results.extend(
            _session_errors(
                [session_report], {result.nodeid: result for result in results}
            )
        )
        _print_terminal(
            results,
            sorted(set(self.warning_messages)),
            context=self.context,
            verbose_results=False,
        )


def _outcome_style(outcome: str) -> str:
    if outcome in {"failed", "error"}:
        return "bold red"
    if outcome == "passed":
        return "bold green"
    if outcome == MANUAL_OUTCOME_SUBTYPE:
        return "bold cyan"
    return "bold yellow"


def _failure_message(detail: str, fallback: str) -> str:
    lines = [line.strip() for line in detail.splitlines() if line.strip()]
    return lines[-1] if lines else fallback


def _xml_safe(value: str) -> str:
    return "".join(
        character
        if (
            character in "\t\n\r"
            or 0x20 <= ord(character) <= 0xD7FF
            or 0xE000 <= ord(character) <= 0xFFFD
            or 0x10000 <= ord(character) <= 0x10FFFF
        )
        else f"#x{ord(character):02X}"
        for character in value
    )


def _write_junit(path: Path, results: Sequence[ItemResult]) -> None:
    counts = Counter(result.outcome for result in results)
    failures = counts["failed"]
    errors = counts["error"]
    skipped = counts["skipped"] + counts["xfailed"]
    duration = sum(result.duration for result in results)
    testsuites = ET.Element(
        "testsuites",
        {
            "name": "pl-e2e-test",
            "tests": str(len(results)),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "time": f"{duration:.6f}",
        },
    )
    testsuite = ET.SubElement(
        testsuites,
        "testsuite",
        {
            "name": "pl-e2e-test",
            "tests": str(len(results)),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "time": f"{duration:.6f}",
        },
    )
    for result in results:
        testcase = ET.SubElement(
            testsuite,
            "testcase",
            {
                "classname": "prairielearn_e2e",
                "name": _xml_safe(result.nodeid),
                "time": f"{result.duration:.6f}",
            },
        )
        if result.outcome == "failed":
            failure = ET.SubElement(
                testcase,
                "failure",
                {"message": _xml_safe(_failure_message(result.detail, "test failed"))},
            )
            failure.text = _xml_safe(result.detail)
        elif result.outcome == "error":
            error = ET.SubElement(
                testcase,
                "error",
                {"message": _xml_safe(_failure_message(result.detail, "test error"))},
            )
            error.text = _xml_safe(result.detail)
        elif result.outcome in {"skipped", "xfailed"}:
            attributes = {"message": _xml_safe(result.reason or "skipped")}
            if result.outcome_subtype == MANUAL_OUTCOME_SUBTYPE:
                attributes["type"] = MANUAL_OUTCOME_SUBTYPE
            ET.SubElement(
                testcase,
                "skipped",
                attributes,
            )

        stdout = "\n".join(
            content
            for heading, content in result.sections
            if "stdout" in heading.lower()
        )
        stderr = "\n".join(
            content
            for heading, content in result.sections
            if "stderr" in heading.lower() or "log" in heading.lower()
        )
        if stdout:
            ET.SubElement(testcase, "system-out").text = _xml_safe(stdout)
        if stderr:
            ET.SubElement(testcase, "system-err").text = _xml_safe(stderr)

    ET.indent(testsuites)
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            ET.ElementTree(testsuites).write(
                temporary, encoding="utf-8", xml_declaration=True
            )
        os.replace(temporary_name, path)
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except FileNotFoundError:
                pass


def merge_reports(
    inputs: Sequence[Path],
    junitxml: Path,
    *,
    context: CliContext | None = None,
) -> int:
    """Validate and merge shard reports, returning a process exit status."""

    report_paths = _report_paths(inputs)
    if junitxml.resolve() in report_paths:
        raise ReportError("JUnit output path must not overwrite an input report")
    try:
        junitxml.unlink(missing_ok=True)
    except OSError as exc:
        raise ReportError(f"unable to replace {junitxml}: {exc}") from exc
    reports = [_load_report(path) for path in report_paths]
    full_nodeids = _validate_reports(reports)
    missing_expected_errors = _expected_error_audit(reports)
    phases = _phases_by_nodeid(reports)
    results = [_item_result(nodeid, phases.get(nodeid, ())) for nodeid in full_nodeids]
    results.extend(
        _session_errors(reports, {result.nodeid: result for result in results})
    )
    if not any(result.outcome in {"failed", "error"} for result in results):
        results.extend(
            ItemResult(
                nodeid=(
                    "prairielearn_e2e::expected_error_audit"
                    f"[{group.question}:{group.method}]"
                ),
                outcome="failed",
                duration=0.0,
                detail=(
                    f"Expected upstream error was not observed for {group.question} "
                    f"during {group.method}; all selected cases passed. "
                    f"Remove or update expected_errors in {group.config_path}."
                ),
                sections=(),
            )
            for group in missing_expected_errors
        )
    warnings = sorted(
        {
            str(warning.get("message", ""))
            for report in reports
            for warning in _expect_list(report.get("warnings", []), "warnings")
            if isinstance(warning, dict) and warning.get("message")
        }
    )
    _print_terminal(results, warnings, context=context)
    _write_junit(junitxml, results)
    return int(any(result.outcome in {"failed", "error"} for result in results))


def main(argv: Sequence[str] | None = None) -> int:
    """Compatibility wrapper around the unified Cyclopts application."""

    from .cli import main as cli_main

    return cli_main(["reports", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    raise SystemExit(main())
