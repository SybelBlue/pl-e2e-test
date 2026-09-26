from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from prairielearn_e2e.reporting import (
    REPORT_SCHEMA_VERSION,
    ReportError,
    ShardReportRecorder,
    main,
    merge_reports,
    write_empty_shard_report,
)
from prairielearn_e2e.sharding import Shard


def _phase(
    nodeid: str,
    when: str,
    outcome: str,
    *,
    detail: str | None = None,
    wasxfail: str | None = None,
) -> dict[str, object]:
    phase: dict[str, object] = {
        "nodeid": nodeid,
        "when": when,
        "outcome": outcome,
        "duration": 0.25,
        "longrepr": detail,
        "sections": [],
    }
    if wasxfail is not None:
        phase["wasxfail"] = wasxfail
    return phase


def _complete(nodeid: str, outcome: str = "passed") -> list[dict[str, object]]:
    return [
        _phase(nodeid, "setup", "passed"),
        _phase(
            nodeid,
            "call",
            outcome,
            detail="assert 1 == 2" if outcome == "failed" else None,
        ),
        _phase(nodeid, "teardown", "passed"),
    ]


def _write_report(
    path: Path,
    shard: Shard,
    full: list[str],
    selected: list[str],
    reports: list[dict[str, object]],
    *,
    exit_status: int = 0,
    fuzz_seed: int | None = 12345,
) -> None:
    recorder = ShardReportRecorder(path, shard, fuzz_seed)
    recorder.set_collection(full, selected)
    recorder.reports.extend(reports)
    recorder.write(exit_status)


def test_merge_reports_writes_terminal_and_junit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    full = ["suite.py::test_a", "suite.py::test_b", "suite.py::test_c"]
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    _write_report(
        report_dir / "one.pl-e2e-report.json",
        Shard(1, 2),
        full,
        [full[0], full[2]],
        _complete(full[0]) + _complete(full[2]),
    )
    _write_report(
        report_dir / "two.pl-e2e-report.json",
        Shard(2, 2),
        full,
        [full[1]],
        [
            _phase(full[1], "setup", "passed"),
            _phase(full[1], "call", "skipped", detail="not supported"),
            _phase(full[1], "teardown", "passed"),
        ],
    )
    junit = tmp_path / "combined.xml"

    assert merge_reports([report_dir], junit) == 0

    assert "2 passed, 1 skipped; combined test time: 2.25s" in capsys.readouterr().out
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.attrib == {
        "name": "pl-e2e-test",
        "tests": "3",
        "failures": "0",
        "errors": "0",
        "skipped": "1",
        "time": "2.250000",
    }
    assert [case.attrib["name"] for case in suite.findall("testcase")] == full


def test_merge_accepts_all_empty_diff_shards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    for index in range(1, 4):
        write_empty_shard_report(
            reports / f"{index}.pl-e2e-report.json",
            Shard(index, 3),
            fuzz_seed=12345,
        )
    junit = tmp_path / "combined.xml"

    assert merge_reports([reports], junit) == 0

    assert "no tests ran" in capsys.readouterr().out
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.attrib["tests"] == "0"


def test_merge_reports_marks_failures_and_incomplete_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    full = ["suite.py::test_failure", "suite.py::test_incomplete"]
    report = tmp_path / "only.pl-e2e-report.json"
    _write_report(
        report,
        Shard(1, 1),
        full,
        full,
        _complete(full[0], "failed") + [_phase(full[1], "setup", "passed")],
        exit_status=1,
    )
    junit = tmp_path / "combined.xml"

    assert merge_reports([report], junit) == 1

    output = capsys.readouterr().out
    assert "FAILED suite.py::test_failure" in output
    assert "ERROR    suite.py::test_incomplete" in output
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.attrib["failures"] == "1"
    assert suite.attrib["errors"] == "1"


def test_merge_preserves_setup_teardown_and_xfail_semantics(tmp_path: Path) -> None:
    full = ["setup_error", "teardown_error", "xfail", "xpass"]
    report = tmp_path / "only.pl-e2e-report.json"
    phases = [
        _phase(full[0], "setup", "failed", detail="fixture exploded"),
        _phase(full[0], "teardown", "passed"),
        _phase(full[1], "setup", "passed"),
        _phase(full[1], "call", "passed"),
        _phase(full[1], "teardown", "failed", detail="cleanup exploded"),
        _phase(full[2], "setup", "passed"),
        _phase(full[2], "call", "skipped", wasxfail="known issue"),
        _phase(full[2], "teardown", "passed"),
        _phase(full[3], "setup", "passed"),
        _phase(full[3], "call", "passed", wasxfail="unexpected pass"),
        _phase(full[3], "teardown", "passed"),
    ]
    _write_report(report, Shard(1, 1), full, full, phases, exit_status=1)
    junit = tmp_path / "combined.xml"

    assert merge_reports([report], junit) == 1

    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.attrib["tests"] == "4"
    assert suite.attrib["failures"] == "0"
    assert suite.attrib["errors"] == "2"
    assert suite.attrib["skipped"] == "1"


def test_merge_includes_collection_interruptions_and_warnings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "only.pl-e2e-report.json"
    recorder = ShardReportRecorder(report, Shard(1, 1), 12345)
    recorder.set_collection([], [])
    recorder.collection_errors.append(
        {
            "nodeid": "broken.py",
            "outcome": "failed",
            "longrepr": "SyntaxError: invalid syntax",
            "sections": [],
        }
    )
    recorder.interrupted.append("KeyboardInterrupt")
    recorder.warnings.append({"message": "deprecated question setting"})
    recorder.write(2)
    junit = tmp_path / "combined.xml"

    assert merge_reports([report], junit) == 1

    output = capsys.readouterr().out
    assert "SyntaxError: invalid syntax" in output
    assert "KeyboardInterrupt" in output
    assert "deprecated question setting" in output
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.attrib["errors"] == "1"


def test_merge_rejects_missing_shards(tmp_path: Path) -> None:
    report = tmp_path / "one.pl-e2e-report.json"
    _write_report(report, Shard(1, 2), ["test"], ["test"], _complete("test"))

    with pytest.raises(ReportError, match="missing shard reports: 2/2"):
        merge_reports([report], tmp_path / "combined.xml")


def test_merge_rejects_duplicate_selected_tests(tmp_path: Path) -> None:
    full = ["test"]
    first = tmp_path / "one.pl-e2e-report.json"
    second = tmp_path / "two.pl-e2e-report.json"
    _write_report(first, Shard(1, 2), full, full, _complete("test"))
    _write_report(second, Shard(2, 2), full, full, _complete("test"))

    with pytest.raises(ReportError, match="duplicate selected test"):
        merge_reports([first, second], tmp_path / "combined.xml")


def test_merge_rejects_mixed_fuzz_seeds(tmp_path: Path) -> None:
    full = ["first", "second"]
    first = tmp_path / "one.pl-e2e-report.json"
    second = tmp_path / "two.pl-e2e-report.json"
    _write_report(first, Shard(1, 2), full, ["first"], _complete("first"))
    _write_report(
        second,
        Shard(2, 2),
        full,
        ["second"],
        _complete("second"),
        fuzz_seed=999,
    )

    with pytest.raises(ReportError, match="fuzz seed does not match"):
        merge_reports([first, second], tmp_path / "combined.xml")


def test_merge_rejects_mismatched_collections(tmp_path: Path) -> None:
    first = tmp_path / "one.pl-e2e-report.json"
    second = tmp_path / "two.pl-e2e-report.json"
    _write_report(
        first, Shard(1, 2), ["first", "second"], ["first"], _complete("first")
    )
    _write_report(
        second,
        Shard(2, 2),
        ["first", "different"],
        ["different"],
        _complete("different"),
    )

    with pytest.raises(ReportError, match="collection fingerprint does not match"):
        merge_reports([first, second], tmp_path / "combined.xml")


def test_merge_command_reports_corrupt_and_unsupported_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{", encoding="utf-8")
    assert main([str(corrupt)]) == 2
    assert "unable to read" in capsys.readouterr().err

    unsupported = tmp_path / "unsupported.json"
    unsupported.write_text(
        json.dumps({"schema_version": REPORT_SCHEMA_VERSION + 1}), encoding="utf-8"
    )
    assert main([str(unsupported)]) == 2
    assert "unsupported report schema" in capsys.readouterr().err
