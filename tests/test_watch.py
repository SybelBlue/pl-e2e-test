from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from textual.widgets import DataTable

from prairielearn_e2e import PrairieLearnBackend, QuestionHarness
from prairielearn_e2e.config import HarnessConfig
from prairielearn_e2e.discovery import QuestionCase
from prairielearn_e2e.harness import RefactorSnapshot
from prairielearn_e2e.runtime import PrairieLearnIdentity, RuntimeContext
from prairielearn_e2e.watch import _engine
from prairielearn_e2e.watch._core import BaselineStore, normalize_html, snapshot_fields
from prairielearn_e2e.watch._ui import WatchApp


def _snapshot(**changes: Any) -> RefactorSnapshot:
    original = RefactorSnapshot(
        seed=7,
        generated_params={"a": 1},
        generated_correct_answers={},
        prepared_params={"a": 1, "b": [2]},
        prepared_correct_answers={},
        question_html="<div>\n  <p>Hello</p>\n</div>",
        answer_html="<p>Answer</p>",
    )
    return replace(original, **changes)


def _question(root: Path, name: str = "example") -> QuestionCase:
    directory = root / "questions" / name
    directory.mkdir(parents=True)
    (directory / "info.json").write_text('{"type":"v3"}', encoding="utf-8")
    (directory / "question.html").write_text("<p>Example</p>", encoding="utf-8")
    return QuestionCase(directory, root)


def test_snapshot_captures_generated_and_prepared_values(tmp_path: Path) -> None:
    schema = tmp_path / ".prairielearn" / "schemas"
    schema.mkdir(parents=True)
    (schema / "infoQuestion.json").write_text("{}", encoding="utf-8")
    question = _question(tmp_path)
    (question.directory / "server.py").write_text(
        "def generate(data):\n"
        "    data['params']['stage'] = 'generated'\n"
        "def prepare(data):\n"
        "    data['params']['stage'] = 'prepared'\n",
        encoding="utf-8",
    )

    class Backend:
        def __init__(self) -> None:
            self.elements: dict[str, object] = {}

        def process(
            self, phase: str, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            return (html if phase == "render" else None), set()

        def unresolved_elements(self, html: str) -> set[str]:
            return set()

    snapshot = QuestionHarness(
        question, cast(PrairieLearnBackend, Backend()), config=HarnessConfig()
    ).run_refactor_snapshot(7)
    assert snapshot.generated_params == {"stage": "generated"}
    assert snapshot.prepared_params == {"stage": "prepared"}
    assert snapshot.question_html == "<p>Example</p>"
    assert snapshot.answer_html == "<p>Example</p>"


def test_baseline_detects_data_and_panel_shifts(tmp_path: Path) -> None:
    store = BaselineStore(tmp_path / "baseline.sqlite")
    try:
        first = snapshot_fields(_snapshot(), ignore_whitespace=True)
        assert store.compare("example", 7, first) == (True, ())
        assert store.compare(
            "example",
            7,
            snapshot_fields(
                _snapshot(question_html="<div><p>Hello</p></div>"),
                ignore_whitespace=True,
            ),
        ) == (False, ())
        _, drifts = store.compare(
            "example",
            7,
            snapshot_fields(
                _snapshot(
                    prepared_params={"a": 2, "b": [2]}, question_html="<p>Changed</p>"
                ),
                ignore_whitespace=True,
            ),
        )
        assert [drift.field for drift in drifts] == ["panel.question", "prepare.params"]
        assert drifts[1].paths == ("/a",)
        assert "-  <p>Hello</p>" in drifts[0].unified_diff()
    finally:
        store.close()


def test_html_normalization_preserves_preformatted_content() -> None:
    assert (
        normalize_html("<div>\n <p>x</p>\n</div>", ignore_whitespace=True)
        == "<div><p>x</p></div>"
    )
    assert normalize_html("<pre>a  b</pre>", ignore_whitespace=True) != normalize_html(
        "<pre>a b</pre>", ignore_whitespace=True
    )
    assert normalize_html("<div>\n</div>", ignore_whitespace=False) == "<div>\n</div>"


def test_watch_globs_and_change_routing(tmp_path: Path) -> None:
    first = _question(tmp_path, "first")
    second = _question(tmp_path, "second")
    selector = _engine.WatchSelector(
        tmp_path, ("questions/**/*.py", "serverFilesCourse/**")
    )
    local = first.directory / "server.py"
    local.write_text("x = 1\n", encoding="utf-8")
    shared = tmp_path / "serverFilesCourse" / "utils.py"
    shared.parent.mkdir()
    shared.write_text("x = 1\n", encoding="utf-8")
    assert selector.relevant((local, tmp_path / "README.md")) == (
        Path("questions/first/server.py"),
    )
    assert selector.relevant((local,)) == ()
    selected, full, novel = selector.route(
        (Path("questions/first/server.py"),), (first, second)
    )
    assert (selected, full, novel) == ({"first"}, False, set())
    selected, full, novel = selector.route(
        (Path("serverFilesCourse/utils.py"),), (first, second)
    )
    assert (selected, full, novel) == (set(), True, set())
    assert selector.relevant((shared,)) == (Path("serverFilesCourse/utils.py"),)


def test_watch_respects_ignores_but_observes_hidden_question_config(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    question = _question(tmp_path)
    (tmp_path / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pl-e2e-test]\ndiffignore = ["README.md"]\n', encoding="utf-8"
    )
    config = question.directory / ".question-e2e.json"
    config.write_text("{}\n", encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("Notes\n", encoding="utf-8")
    log = tmp_path / "run.log"
    log.write_text("Output\n", encoding="utf-8")
    selector = _engine.WatchSelector(tmp_path, ())
    assert selector.relevant((config, readme, log)) == (
        Path("questions/example/.question-e2e.json"),
    )


def test_engine_keeps_fixed_seeds_and_reports_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _question(tmp_path)
    runtime_root = tmp_path / "runtime"
    (runtime_root / "elements").mkdir(parents=True)
    runtime = RuntimeContext(
        PrairieLearnIdentity("https://example.test/pl.git", "exact", "a" * 40),
        runtime_root,
        None,
    )
    monkeypatch.setattr(_engine, "active_runtime", lambda: runtime)
    engine = _engine.WatchEngine(
        root=tmp_path,
        question_paths=(),
        seed_count=2,
        master_seed=123,
        jobs=2,
        patterns=(),
        ignore_whitespace=True,
        exit_on_drift=True,
        config=None,
    )
    monkeypatch.setattr(engine, "_watch_files", lambda: engine.stop.wait())
    seen_seeds: list[tuple[int, ...]] = []

    def collect(
        qids: set[str], sink: _engine.EventSink, elements: Path, commit: str
    ) -> list[_engine.VariantRun]:
        del sink, elements, commit
        assert qids == {"example"}
        seeds = engine.seeds["example"]
        seen_seeds.append(seeds)
        changed = len(seen_seeds) == 2
        return [
            _engine.VariantRun(
                "example",
                seed,
                snapshot=replace(
                    _snapshot(),
                    seed=seed,
                    question_html="<p>changed</p>" if changed else "<p>before</p>",
                ),
            )
            for seed in seeds
        ]

    monkeypatch.setattr(engine, "_collect", collect)
    reports: list[_engine.CycleReport] = []

    def sink(event: _engine.WatchEvent) -> None:
        if event.report is not None:
            reports.append(event.report)
            if len(reports) == 1:
                engine.command("rerun")

    assert engine.run(sink) == 1
    assert seen_seeds[0] == seen_seeds[1]
    assert reports[0].baselined == 2
    assert reports[1].shifted == 2


def test_unrelated_check_preserves_existing_shift(tmp_path: Path) -> None:
    engine = _engine.WatchEngine(
        root=tmp_path,
        question_paths=(),
        seed_count=1,
        master_seed=123,
        jobs=1,
        patterns=(),
        ignore_whitespace=True,
        exit_on_drift=False,
        config=None,
    )
    store = BaselineStore(tmp_path / "baseline.sqlite")
    try:
        first = _engine.VariantRun("first", 7, snapshot=_snapshot())
        second = _engine.VariantRun("second", 7, snapshot=_snapshot())
        engine._report((first, second), ("initial",), store, 0.1)
        shift = _engine.VariantRun(
            "first", 7, snapshot=_snapshot(question_html="<p>shifted</p>")
        )
        assert engine._report((shift,), ("first",), store, 0.1).shifted == 1
        later = engine._report((second,), ("second",), store, 0.1)
        assert later.shifted == 1
        assert [(row.qid, row.status) for row in later.rows] == [("first", "shifted")]
    finally:
        store.close()


def test_fresh_workers_reload_same_size_shared_module_edit(tmp_path: Path) -> None:
    schema = tmp_path / ".prairielearn" / "schemas"
    schema.mkdir(parents=True)
    (schema / "infoQuestion.json").write_text("{}", encoding="utf-8")
    question = _question(tmp_path)
    (question.directory / "question.html").write_text(
        "<p>{{params.value}}</p>", encoding="utf-8"
    )
    (question.directory / "server.py").write_text(
        "from shared import VALUE\n"
        "def generate(data):\n"
        "    data['params']['value'] = VALUE\n",
        encoding="utf-8",
    )
    shared = tmp_path / "serverFilesCourse" / "shared.py"
    shared.parent.mkdir()
    shared.write_text("VALUE = 'before'\n", encoding="utf-8")
    first_mtime = shared.stat().st_mtime_ns
    elements = tmp_path / "elements"
    elements.mkdir()
    engine = _engine.WatchEngine(
        root=tmp_path,
        question_paths=(),
        seed_count=1,
        master_seed=123,
        jobs=1,
        patterns=(),
        ignore_whitespace=True,
        exit_on_drift=False,
        config=None,
    )
    engine._discover()
    first = engine._collect({"example"}, lambda _: None, elements, "a" * 40)
    assert first[0].snapshot is not None
    assert first[0].snapshot.question_html == "<p>before</p>"

    shared.write_text("VALUE = 'after!'\n", encoding="utf-8")
    os.utime(shared, ns=(first_mtime, first_mtime))
    second = engine._collect({"example"}, lambda _: None, elements, "a" * 40)
    assert second[0].snapshot is not None
    assert second[0].snapshot.question_html == "<p>after!</p>"


def test_expected_error_matches_only_the_failing_snapshot_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = tmp_path / ".prairielearn" / "schemas"
    schema.mkdir(parents=True)
    (schema / "infoQuestion.json").write_text("{}", encoding="utf-8")
    question = _question(tmp_path)
    (question.directory / "server.py").write_text(
        "def generate(data):\n    raise ValueError('known failure')\n",
        encoding="utf-8",
    )
    (question.directory / ".question-e2e.json").write_text(
        '{"expected_errors":{"render":[{"match":"known failure","reason":"upstream"}]}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(_engine, "_WORKER_BACKEND", object())
    monkeypatch.setattr(_engine, "_WORKER_CONFIG", HarnessConfig())
    first = _engine._run_variant("example", str(question.directory), str(tmp_path), 7)
    assert first.status == "error"

    (question.directory / ".question-e2e.json").write_text(
        '{"expected_errors":{"generate":[{"match":"known failure","reason":"upstream"}]}}',
        encoding="utf-8",
    )
    second = _engine._run_variant("example", str(question.directory), str(tmp_path), 7)
    assert second.status == "xfailed"


def test_tui_shows_aggregate_status_and_selected_diff() -> None:
    stop = threading.Event()

    class FakeEngine:
        master_seed = 123
        seed_count = 2
        jobs = 1

        def run(self, sink: _engine.EventSink) -> int:
            sink(
                _engine.WatchEvent(
                    "report",
                    report=_engine.CycleReport(
                        trigger=("questions/example/server.py",),
                        rows=(
                            _engine.WatchRow(
                                "example",
                                7,
                                "shifted",
                                "panel.question",
                                (
                                    _engine.FieldDrift(
                                        "panel.question",
                                        "html",
                                        "<p>old</p>\n",
                                        "<p>new</p>\n",
                                    ),
                                ),
                            ),
                        ),
                        total=2,
                        unchanged=1,
                        baselined=0,
                        shifted=1,
                        errors=0,
                        skipped=0,
                        unbaselined=0,
                        elapsed=0.1,
                    ),
                )
            )
            stop.wait(timeout=5)
            return 1

        def command(self, value: str) -> None:
            if value == "quit":
                stop.set()

    async def exercise() -> None:
        app = WatchApp(cast(_engine.WatchEngine, FakeEngine()))
        async with app.run_test() as pilot:
            await pilot.pause()
            summary = str(app.query_one("#summary").render())
            assert "1 shifted" in summary
            assert len(app.query_one("#results", DataTable).rows) == 1
            assert "panel.question" in app.rows["0"].detail
            assert not stop.is_set()
            await pilot.press("q")
            await pilot.pause()
            assert stop.is_set()

    asyncio.run(exercise())
