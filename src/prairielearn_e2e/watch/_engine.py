"""Watch course edits against fixed, per-seed refactor snapshots."""

from __future__ import annotations

import glob
import hashlib
import multiprocessing
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import warnings
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from ..discovery import QuestionCase, discover_questions, variant_seeds
from ..errors import HarnessError, UnsupportedQuestion
from ..fuzz import e2e_diff_ignored_files, load_e2e_diff_ignore
from ..harness import RefactorSnapshot, SnapshotPhaseError
from ..runtime import active_runtime
from ..ui import CliContext
from ._core import BaselineStore, FieldDrift, snapshot_fields

type QueueItem = tuple[str, object]
type EventSink = Callable[["WatchEvent"], None]


@dataclass(frozen=True, slots=True)
class VariantRun:
    qid: str
    seed: int
    snapshot: RefactorSnapshot | None = None
    status: Literal["ok", "error", "skipped", "xfailed"] = "ok"
    detail: str = ""


@dataclass(frozen=True, slots=True)
class WatchRow:
    qid: str
    seed: int | None
    status: str
    detail: str = ""
    drifts: tuple[FieldDrift, ...] = ()


@dataclass(frozen=True, slots=True)
class WatchEvent:
    kind: Literal["progress", "report", "notice"]
    message: str = ""
    completed: int = 0
    total: int = 0
    report: CycleReport | None = None


@dataclass(frozen=True, slots=True)
class CycleReport:
    trigger: tuple[str, ...]
    rows: tuple[WatchRow, ...]
    total: int
    unchanged: int
    baselined: int
    shifted: int
    errors: int
    skipped: int
    unbaselined: int
    elapsed: float


_WORKER_BACKEND: Any = None
_WORKER_CONFIG: Any = None


def _init_worker(root: str, elements: str, commit: str, config: str | None) -> None:
    from ..backend import PrairieLearnBackend
    from ..config import load_config

    global _WORKER_BACKEND, _WORKER_CONFIG
    # A fresh cache location prevents same-second, same-size edits to imported
    # course modules from reusing a stale .pyc produced by an earlier batch.
    sys.pycache_prefix = os.fspath(
        Path(elements).parent / f"pycache-{os.getpid()}-{secrets.token_hex(4)}"
    )
    sys.dont_write_bytecode = True
    _WORKER_CONFIG = load_config(Path(config) if config else None, course_root=root)
    _WORKER_BACKEND = PrairieLearnBackend(
        course_root=Path(root), core_elements_path=Path(elements), commit=commit
    )


def _run_variant(qid: str, directory: str, root: str, seed: int) -> VariantRun:
    from ..harness import QuestionHarness

    question = QuestionCase(Path(directory), Path(root))
    local_config = None
    try:
        local_config = question.e2e_config()
        blocked = next(
            (
                (method, local_config.skip_methods[method])
                for method in ("generate", "prepare", "render")
                if method in local_config.skip_methods
            ),
            None,
        )
        if blocked is not None:
            return VariantRun(
                qid, seed, status="skipped", detail=f"{blocked[0]}: {blocked[1]}"
            )
        with warnings.catch_warnings(record=True) as caught:
            snapshot = QuestionHarness(
                question, _WORKER_BACKEND, config=_WORKER_CONFIG
            ).run_refactor_snapshot(
                seed, check_references="references" not in local_config.skip_methods
            )
        detail = "\n".join(str(item.message) for item in caught)
        return VariantRun(qid, seed, snapshot=snapshot, detail=detail)
    except UnsupportedQuestion as exc:
        return VariantRun(qid, seed, status="skipped", detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - question code is the subject under test
        if isinstance(exc, SnapshotPhaseError) and local_config is not None:
            for rule in local_config.expected_errors.get(exc.method, ()):
                if rule.matches(exc.cause):
                    return VariantRun(
                        qid,
                        seed,
                        status="xfailed",
                        detail=f"{exc.method}: {rule.reason}",
                    )
        return VariantRun(qid, seed, status="error", detail=traceback.format_exc())


class WatchSelector:
    """Map debounced repository-relative edits to selected question IDs."""

    def __init__(self, root: Path, patterns: Sequence[str]) -> None:
        self.root = root.resolve()
        if not patterns:
            patterns = ("**",)
        self.patterns = []
        for pattern in patterns:
            if (
                not pattern
                or Path(pattern).is_absolute()
                or ".." in Path(pattern).parts
            ):
                raise ValueError(f"watch glob must be repository-relative: {pattern!r}")
            self.patterns.append(
                glob.translate(pattern, recursive=True, include_hidden=True)
            )
        import re

        self.matchers = [re.compile(pattern) for pattern in self.patterns]
        self.fingerprints: dict[Path, str | None] = {}

    def _git_ignored(self, paths: Sequence[Path]) -> set[Path]:
        if not paths:
            return set()
        try:
            result = subprocess.run(
                [
                    "git",
                    "-C",
                    os.fspath(self.root),
                    "check-ignore",
                    "--no-index",
                    "-z",
                    "--stdin",
                ],
                input=b"\0".join(os.fsencode(path) for path in paths) + b"\0",
                capture_output=True,
                check=False,
            )
        except OSError:
            return set()
        if result.returncode not in (0, 1):
            return set()
        return {Path(os.fsdecode(path)) for path in result.stdout.split(b"\0") if path}

    def relevant(self, paths: Sequence[Path]) -> tuple[Path, ...]:
        candidates: list[Path] = []
        for raw in paths:
            path = Path(raw).resolve()
            try:
                relative = path.relative_to(self.root)
            except ValueError:
                continue
            if (
                any(
                    part
                    in {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"}
                    for part in relative.parts
                )
                or relative.name == ".DS_Store"
            ):
                continue
            if path.is_dir() or not any(
                matcher.fullmatch(relative.as_posix()) for matcher in self.matchers
            ):
                continue
            candidates.append(relative)
        if not candidates:
            return ()
        ignored = self._git_ignored(candidates)
        try:
            ignore_rules = load_e2e_diff_ignore(self.root / "pyproject.toml")
        except (OSError, TypeError, ValueError):
            # A partially written config is still a shared-file edit worth
            # checking; the worker will report its config error and recover.
            ignore_rules = []
        ignored.update(e2e_diff_ignored_files(candidates, ignore_rules))
        changed = []
        for relative in sorted(set(candidates), key=lambda path: path.as_posix()):
            if relative in ignored:
                continue
            path = self.root / relative
            try:
                digest = hashlib.blake2b(path.read_bytes(), digest_size=16).hexdigest()
            except FileNotFoundError:
                digest = None
            if relative in self.fingerprints and self.fingerprints[relative] == digest:
                continue
            self.fingerprints[relative] = digest
            changed.append(relative)
        return tuple(changed)

    @staticmethod
    def route(
        paths: Sequence[Path], questions: Sequence[QuestionCase]
    ) -> tuple[set[str], bool, set[str]]:
        selected: set[str] = set()
        novel: set[str] = set()
        all_questions = False
        for path in paths:
            if not path.parts or path.parts[0] != "questions":
                all_questions = True
                continue
            match = next(
                (
                    question
                    for question in questions
                    if path == question.directory.relative_to(question.course_root)
                    or question.directory.relative_to(question.course_root)
                    in path.parents
                ),
                None,
            )
            if match is not None:
                selected.add(match.qid)
            else:
                novel.add(path.parent.as_posix())
        return selected, all_questions, novel


class WatchEngine:
    def __init__(
        self,
        *,
        root: Path,
        question_paths: Sequence[Path],
        seed_count: int,
        master_seed: int,
        jobs: int,
        patterns: Sequence[str],
        ignore_whitespace: bool,
        exit_on_drift: bool,
        config: Path | None,
    ) -> None:
        if seed_count < 1 or seed_count > 2**32:
            raise ValueError("--seed-count must be between 1 and 4294967296")
        if jobs < 1:
            raise ValueError("--jobs must be at least 1")
        self.root = root.resolve()
        self.question_paths = tuple(question_paths) or (Path("questions"),)
        self.seed_count = seed_count
        self.master_seed = master_seed
        self.jobs = jobs
        self.selector = WatchSelector(self.root, patterns)
        self.ignore_whitespace = ignore_whitespace
        self.exit_on_drift = exit_on_drift
        self.config = config
        self.events: queue.Queue[QueueItem] = queue.Queue()
        self.stop = threading.Event()
        self.questions: list[QuestionCase] = []
        self.seeds: dict[str, tuple[int, ...]] = {}
        self.outcomes: dict[tuple[str, int], tuple[str, bool, WatchRow | None]] = {}
        self.novel_questions: set[str] = set()
        self.last_report: CycleReport | None = None

    def command(self, value: Literal["rerun", "rebaseline", "quit"]) -> None:
        self.events.put((value, None))

    def _discover(self) -> None:
        self.questions = discover_questions(self.question_paths, self.root)
        self.seeds = {
            question.qid: variant_seeds(
                question.unvalidated_metadata(),
                self.seed_count,
                self.master_seed,
                regression_seeds=question.e2e_config().regression_seeds,
            )
            for question in self.questions
        }

    def _watch_files(self) -> None:
        try:
            from watchfiles import watch

            for changes in watch(
                self.root,
                watch_filter=None,
                debounce=300,
                step=50,
                stop_event=self.stop,
                raise_interrupt=False,
            ):
                self.events.put(("files", tuple(Path(path) for _, path in changes)))
        except Exception as exc:  # noqa: BLE001 - watcher failure must reach the UI
            self.events.put(("watch_error", str(exc)))

    def _collect(
        self, qids: set[str], sink: EventSink, elements: Path, commit: str
    ) -> list[VariantRun]:
        tasks = [
            (question.qid, os.fspath(question.directory), os.fspath(self.root), seed)
            for question in self.questions
            if question.qid in qids
            for seed in self.seeds[question.qid]
        ]
        sink(WatchEvent("progress", completed=0, total=len(tasks)))
        runs: list[VariantRun] = []
        if not tasks:
            return runs
        with ProcessPoolExecutor(
            max_workers=min(self.jobs, len(tasks)),
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_worker,
            initargs=(
                os.fspath(self.root),
                os.fspath(elements),
                commit,
                os.fspath(self.config) if self.config else None,
            ),
        ) as pool:
            futures = {pool.submit(_run_variant, *task): task for task in tasks}
            for future in as_completed(futures):
                qid, _, _, seed = futures[future]
                try:
                    runs.append(future.result())
                except Exception as exc:  # noqa: BLE001 - a dead worker is a reported failure
                    runs.append(VariantRun(qid, seed, status="error", detail=str(exc)))
                sink(WatchEvent("progress", completed=len(runs), total=len(tasks)))
        return sorted(runs, key=lambda run: (run.qid, run.seed))

    def _drain(self) -> tuple[tuple[Path, ...], bool, bool, bool, str | None]:
        files: list[Path] = []
        rerun = rebaseline = quit_requested = False
        watch_error = None
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "files":
                files.extend(value)  # type: ignore[arg-type]
            elif kind == "rerun":
                rerun = True
            elif kind == "rebaseline":
                rebaseline = True
            elif kind == "quit":
                quit_requested = True
            elif kind == "watch_error":
                watch_error = str(value)
        return tuple(files), rerun, rebaseline, quit_requested, watch_error

    def _report(
        self,
        runs: Sequence[VariantRun],
        trigger: Sequence[str],
        store: BaselineStore,
        elapsed: float,
        novel: set[str] | frozenset[str] = frozenset(),
    ) -> CycleReport:
        unchanged = baselined = 0
        for run in runs:
            key = (run.qid, run.seed)
            if run.status == "error":
                row = WatchRow(run.qid, run.seed, "error", run.detail)
                self.outcomes[key] = ("error", not store.has(run.qid, run.seed), row)
            elif run.status in {"skipped", "xfailed"}:
                row = WatchRow(run.qid, run.seed, run.status, run.detail)
                self.outcomes[key] = (run.status, not store.has(run.qid, run.seed), row)
            else:
                assert run.snapshot is not None
                fresh, drifts = store.compare(
                    run.qid,
                    run.seed,
                    snapshot_fields(
                        run.snapshot, ignore_whitespace=self.ignore_whitespace
                    ),
                )
                if fresh:
                    baselined += 1
                    self.outcomes[key] = ("ok", False, None)
                elif drifts:
                    fields = ", ".join(drift.field for drift in drifts)
                    row = WatchRow(run.qid, run.seed, "shifted", fields, drifts)
                    self.outcomes[key] = ("shifted", False, row)
                else:
                    unchanged += 1
                    self.outcomes[key] = ("ok", False, None)
        self.novel_questions.update(novel)
        rows = [row for _, _, row in self.outcomes.values() if row is not None]
        rows.extend(
            WatchRow(path, None, "new", "New question; press b to baseline")
            for path in self.novel_questions
        )
        rows.sort(key=lambda row: (row.qid, -1 if row.seed is None else row.seed))
        shifted = sum(status == "shifted" for status, _, _ in self.outcomes.values())
        errors = sum(status == "error" for status, _, _ in self.outcomes.values())
        skipped = sum(
            status in {"skipped", "xfailed"} for status, _, _ in self.outcomes.values()
        )
        unbaselined = len(self.novel_questions) + sum(
            missing for _, missing, _ in self.outcomes.values()
        )
        return CycleReport(
            tuple(trigger),
            tuple(rows),
            len(runs),
            unchanged,
            baselined,
            shifted,
            errors,
            skipped,
            unbaselined,
            elapsed,
        )

    def run(self, sink: EventSink) -> int:
        runtime = active_runtime()
        if runtime is None:
            raise HarnessError("watch mode requires an active PrairieLearn runtime")
        self._discover()
        with TemporaryDirectory(prefix="pl-e2e-watch-") as temporary:
            temp = Path(temporary)
            # The cached runtime must not be written to by question code.
            elements = temp / "elements"
            shutil.copytree(runtime.elements_path, elements)
            store = BaselineStore(temp / "baseline.sqlite")
            watcher = threading.Thread(target=self._watch_files, daemon=True)
            watcher.start()
            try:
                selected = set(self.seeds)
                trigger = ("initial baseline",)
                pending_novel: set[str] = set()
                while not self.stop.is_set():
                    started = time.monotonic()
                    runs = self._collect(
                        selected, sink, elements, runtime.identity.commit
                    )
                    raw, rerun, rebaseline, quit_requested, watch_error = self._drain()
                    if watch_error is not None:
                        sink(
                            WatchEvent(
                                "notice", message=f"File watcher failed: {watch_error}"
                            )
                        )
                        return 2
                    if quit_requested:
                        break
                    changed = self.selector.relevant(raw)
                    if changed or rerun or rebaseline:
                        sink(
                            WatchEvent(
                                "notice",
                                message="New edits queued; superseding this batch",
                            )
                        )
                        if rebaseline:
                            store.clear()
                            self._discover()
                            self.outcomes.clear()
                            self.novel_questions.clear()
                            pending_novel.clear()
                        routed, full, novel = self.selector.route(
                            changed, self.questions
                        )
                        pending_novel.update(novel)
                        selected = (
                            set(self.seeds) if full or rerun or rebaseline else routed
                        )
                        trigger = tuple(path.as_posix() for path in changed) or (
                            "manual rerun",
                        )
                        if selected:
                            continue
                        if novel:
                            runs = []
                    report = self._report(
                        runs, trigger, store, time.monotonic() - started, pending_novel
                    )
                    self.last_report = report
                    sink(WatchEvent("report", report=report))
                    pending_novel.clear()
                    if self.exit_on_drift and (report.shifted or report.errors):
                        return 1
                    while not self.stop.is_set():
                        try:
                            item = self.events.get(timeout=0.1)
                        except queue.Empty:
                            continue
                        self.events.put(item)
                        raw, rerun, rebaseline, quit_requested, watch_error = (
                            self._drain()
                        )
                        if watch_error is not None:
                            sink(
                                WatchEvent(
                                    "notice",
                                    message=f"File watcher failed: {watch_error}",
                                )
                            )
                            return 2
                        if quit_requested:
                            self.stop.set()
                            break
                        changed = self.selector.relevant(raw)
                        if rebaseline:
                            store.clear()
                            self._discover()
                            self.outcomes.clear()
                            self.novel_questions.clear()
                            pending_novel.clear()
                        routed, full, novel = self.selector.route(
                            changed, self.questions
                        )
                        pending_novel.update(novel)
                        selected = (
                            set(self.seeds) if full or rerun or rebaseline else routed
                        )
                        if selected or novel:
                            trigger = tuple(path.as_posix() for path in changed) or (
                                "new baseline" if rebaseline else "manual rerun",
                            )
                            break
                return int(
                    bool(
                        self.last_report
                        and (self.last_report.shifted or self.last_report.errors)
                    )
                )
            finally:
                self.stop.set()
                watcher.join(timeout=2)
                store.close()


def run_watch(
    *,
    course_root: Path,
    question_paths: Sequence[Path] = (),
    seed_count: int = 10,
    fuzz_seed: int | None = None,
    jobs: int = 4,
    watch_patterns: Sequence[str] = (),
    ignore_whitespace: bool = True,
    exit_on_drift: bool = False,
    config: Path | None = None,
    context: CliContext | None = None,
) -> int:
    ui = context or CliContext()
    engine = WatchEngine(
        root=course_root,
        question_paths=question_paths,
        seed_count=seed_count,
        master_seed=secrets.randbits(64) if fuzz_seed is None else fuzz_seed,
        jobs=jobs,
        patterns=watch_patterns,
        ignore_whitespace=ignore_whitespace,
        exit_on_drift=exit_on_drift,
        config=config,
    )
    if ui.out.is_terminal:
        from ._ui import run_tui

        return run_tui(engine)

    ui.out.print(
        f"Watching {course_root} | master seed {engine.master_seed} | "
        f"{seed_count} generated seeds per question | {jobs} jobs",
        markup=False,
    )

    def print_event(event: WatchEvent) -> None:
        if event.kind == "notice":
            ui.out.print(event.message, markup=False)
        elif event.kind == "report" and event.report is not None:
            report = event.report
            ui.out.print(
                f"Checked {report.total} seeds in {report.elapsed:.1f}s: "
                f"{report.unchanged} unchanged, {report.baselined} baselined this batch; "
                f"current: {report.shifted} shifted, {report.errors} errors, "
                f"{report.skipped} skipped, {report.unbaselined} unbaselined "
                f"| trigger: {', '.join(report.trigger)}",
                markup=False,
            )
            for row in report.rows:
                if row.status in {"shifted", "error", "new"}:
                    ui.out.print(
                        f"  {row.status.upper()} {row.qid}"
                        + (f" [seed={row.seed}]" if row.seed is not None else "")
                        + f" — {row.detail.splitlines()[-1] if row.detail else ''}",
                        markup=False,
                    )
                    for drift in row.drifts:
                        ui.out.print(drift.unified_diff(), markup=False)

    return engine.run(print_event)
