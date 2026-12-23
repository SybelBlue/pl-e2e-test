from __future__ import annotations

import io
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from rich.console import Console

from prairielearn_e2e.reporting import (
    REPORT_SCHEMA_VERSION,
    ReportError,
    ShardReportRecorder,
    main,
    merge_reports,
    write_empty_shard_report,
)
from prairielearn_e2e.runtime import PrairieLearnIdentity
from prairielearn_e2e.sharding import Shard
from prairielearn_e2e.ui import CliContext

TEST_IDENTITY = PrairieLearnIdentity(
    "https://example.test/PrairieLearn.git", "exact", "a" * 40
)


def _phase(
    nodeid: str,
    when: str,
    outcome: str,
    *,
    detail: str | None = None,
    wasxfail: str | None = None,
    source_location: dict[str, object] | None = None,
    outcome_subtype: str | None = None,
    skip_reason: str | None = None,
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
    if source_location is not None:
        phase["source_location"] = source_location
    if outcome_subtype is not None:
        phase["outcome_subtype"] = outcome_subtype
    if skip_reason is not None:
        phase["skip_reason"] = skip_reason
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
    expected_error: tuple[str, str, str] | None = None,
    expected_error_matched: bool = False,
    prairielearn: PrairieLearnIdentity | None = None,
) -> None:
    recorder = ShardReportRecorder(
        path, shard, fuzz_seed, prairielearn=prairielearn or TEST_IDENTITY
    )
    recorder.set_collection(full, selected)
    recorder.reports.extend(reports)
    if expected_error is not None:
        question, method, config_path = expected_error
        group = recorder.expected_error_audit.require(
            question=question, method=method, config_path=config_path
        )
        if expected_error_matched:
            recorder.expected_error_audit.record_match(group)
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


def test_verbose_variant_summary_includes_references_failure(tmp_path: Path) -> None:
    generated = "suite.py::test_question_generate[q-0]"
    references = "suite.py::test_question_references[q-0]"
    report = tmp_path / "report.pl-e2e-report.json"
    _write_report(
        report,
        Shard(1, 1),
        [generated, references],
        [generated, references],
        _complete(generated) + _complete(references, "failed"),
        exit_status=1,
    )
    output = io.StringIO()
    console = Console(file=output, width=120, force_terminal=False)

    assert (
        merge_reports(
            [report],
            tmp_path / "results.xml",
            context=CliContext(console=console, error_console=console, verbose=1),
        )
        == 1
    )

    lines = output.getvalue().splitlines()
    assert "FAILED q-0" in lines
    assert "PASSED q-0" not in lines
    assert not any(line == f"FAILED {references}" for line in lines)


def test_merge_reports_manual_skips_separately_from_noteworthy_skips(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    full = ["manual-grade", "unsupported-question"]
    report = tmp_path / "report.pl-e2e-report.json"
    phases = [
        _phase(full[0], "setup", "passed"),
        _phase(
            full[0],
            "call",
            "skipped",
            detail="legacy manual detail",
            outcome_subtype="manual",
            skip_reason="question is configured for manual grading",
        ),
        _phase(full[0], "teardown", "passed"),
        _phase(full[1], "setup", "passed"),
        _phase(
            full[1],
            "call",
            "skipped",
            detail="legacy unsupported detail",
            skip_reason="question type is not supported",
        ),
        _phase(full[1], "teardown", "passed"),
    ]
    _write_report(report, Shard(1, 1), full, full, phases)
    junit = tmp_path / "combined.xml"

    assert merge_reports([report], junit) == 0

    output = capsys.readouterr().out
    assert "SKIPPED  unsupported-question — question type is not supported" in output
    assert "SKIPPED  manual-grade" not in output
    assert "1 skipped, 1 manual; combined test time: 1.50s" in output
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.attrib["skipped"] == "2"
    cases = suite.findall("testcase")
    manual = cases[0].find("skipped")
    unsupported = cases[1].find("skipped")
    assert manual is not None
    assert manual.attrib == {
        "message": "question is configured for manual grading",
        "type": "manual",
    }
    assert unsupported is not None
    assert unsupported.attrib == {"message": "question type is not supported"}


def test_merge_reports_preserves_preformatted_failure_output(tmp_path: Path) -> None:
    nodeid = "suite.py::test_failure"
    detail = "failure " + "x" * 120 + " :x:"
    capture = "captured " + "y" * 120 + " :x:"
    phases = _complete(nodeid, "failed")
    phases[1]["longrepr"] = detail
    phases[1]["sections"] = [["Captured stdout", capture]]
    report = tmp_path / "report.pl-e2e-report.json"
    _write_report(report, Shard(1, 1), [nodeid], [nodeid], phases, exit_status=1)
    output = io.StringIO()
    console = Console(file=output, width=40, force_terminal=False)
    context = CliContext(console=console, error_console=console)

    assert merge_reports([report], tmp_path / "results.xml", context=context) == 1

    rendered = output.getvalue()
    assert detail in rendered
    assert capture in rendered
    assert rendered.count(":x:") == 2
    assert "❌" not in rendered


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
            prairielearn=TEST_IDENTITY,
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


def test_merge_reports_preserves_source_pointer_and_canonical_junit_name(
    tmp_path: Path,
) -> None:
    nodeid = (
        ".venv/lib/python3.13/site-packages/prairielearn_e2e/question_tests.py::"
        "test_question_grade[chapter/example[seed=1472634929]]"
    )
    source_location: dict[str, object] = {
        "path": "questions/chapter/example/server.py",
        "line": 42,
        "method": "test",
        "seed": 1472634929,
    }
    phases = [
        _phase(nodeid, "setup", "passed", source_location=source_location),
        _phase(
            nodeid,
            "call",
            "failed",
            detail="question failed",
            source_location=source_location,
        ),
        _phase(nodeid, "teardown", "passed", source_location=source_location),
    ]
    report = tmp_path / "only.pl-e2e-report.json"
    _write_report(report, Shard(1, 1), [nodeid], [nodeid], phases, exit_status=1)
    output = io.StringIO()
    console = Console(file=output, width=40, force_terminal=False)
    context = CliContext(console=console, error_console=console)
    junit = tmp_path / "combined.xml"

    assert merge_reports([report], junit, context=context) == 1

    label = "questions/chapter/example/server.py:42 — test [seed=1472634929]"
    assert f"FAILED   {label}" in output.getvalue().splitlines()
    testcase = ET.parse(junit).getroot().find("testsuite/testcase")
    assert testcase is not None
    assert testcase.attrib["name"] == nodeid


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


def test_merge_audits_expected_errors_across_shards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    full = ["passing-seed", "failing-seed"]
    expected = ("chapter/example", "grade", "questions/example/.question-e2e.json")
    first = tmp_path / "one.pl-e2e-report.json"
    second = tmp_path / "two.pl-e2e-report.json"
    _write_report(
        first,
        Shard(1, 2),
        full,
        [full[0]],
        _complete(full[0]),
        expected_error=expected,
    )
    _write_report(
        second,
        Shard(2, 2),
        full,
        [full[1]],
        [
            _phase(full[1], "setup", "passed"),
            _phase(
                full[1],
                "call",
                "skipped",
                wasxfail="expected upstream error: issue [builtins.TypeError: known]",
            ),
            _phase(full[1], "teardown", "passed"),
        ],
        expected_error=expected,
        expected_error_matched=True,
    )
    junit = tmp_path / "combined.xml"

    assert merge_reports([first, second], junit) == 0

    output = capsys.readouterr().out
    assert "1 passed, 1 xfailed" in output
    skipped = ET.parse(junit).getroot().find("testsuite/testcase/skipped")
    assert skipped is not None
    assert skipped.attrib["message"].startswith("expected upstream error:")


def test_merge_fails_when_expected_error_is_never_observed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "only.pl-e2e-report.json"
    expected = ("chapter/example", "grade", "questions/example/.question-e2e.json")
    _write_report(
        report,
        Shard(1, 1),
        ["passing-seed"],
        ["passing-seed"],
        _complete("passing-seed"),
        expected_error=expected,
    )
    junit = tmp_path / "combined.xml"

    assert merge_reports([report], junit) == 1

    output = capsys.readouterr().out
    assert "Expected upstream error was not observed" in output
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.attrib["failures"] == "1"
    audit_case = suite.findall("testcase")[-1]
    assert "expected_error_audit" in audit_case.attrib["name"]


def test_merge_suppresses_missing_expected_error_after_ordinary_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "only.pl-e2e-report.json"
    _write_report(
        report,
        Shard(1, 1),
        ["failed-seed"],
        ["failed-seed"],
        _complete("failed-seed", "failed"),
        exit_status=1,
        expected_error=(
            "chapter/example",
            "grade",
            "questions/example/.question-e2e.json",
        ),
    )

    assert merge_reports([report], tmp_path / "combined.xml") == 1

    output = capsys.readouterr().out
    assert "Expected upstream error was not observed" not in output


def test_merge_includes_collection_interruptions_and_warnings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "only.pl-e2e-report.json"
    recorder = ShardReportRecorder(
        report, Shard(1, 1), 12345, prairielearn=TEST_IDENTITY
    )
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


def test_merge_rejects_mixed_prairielearn_revisions(tmp_path: Path) -> None:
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
        prairielearn=PrairieLearnIdentity(
            "https://github.com/PrairieLearn/PrairieLearn.git",
            "different",
            "f" * 40,
        ),
    )

    with pytest.raises(ReportError, match="PrairieLearn revisions do not match"):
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


def test_merge_rejects_invalid_expected_error_audit(tmp_path: Path) -> None:
    report = tmp_path / "only.pl-e2e-report.json"
    _write_report(report, Shard(1, 1), ["test"], ["test"], _complete("test"))
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["expected_error_audit"]["matched"] = ["unknown::grade"]
    report.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ReportError, match="matched unknown expected-error group"):
        merge_reports([report], tmp_path / "combined.xml")


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("outcome_subtype", "unknown", "outcome_subtype is invalid"),
        ("skip_reason", 42, "skip_reason is invalid"),
    ],
)
def test_merge_rejects_invalid_outcome_metadata(
    tmp_path: Path, field: str, value: object, message: str
) -> None:
    nodeid = "test"
    report = tmp_path / "only.pl-e2e-report.json"
    phases = [
        _phase(nodeid, "setup", "passed"),
        _phase(nodeid, "call", "skipped"),
        _phase(nodeid, "teardown", "passed"),
    ]
    phases[1][field] = value
    _write_report(report, Shard(1, 1), [nodeid], [nodeid], phases)

    with pytest.raises(ReportError, match=message):
        merge_reports([report], tmp_path / "combined.xml")
