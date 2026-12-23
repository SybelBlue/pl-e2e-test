from __future__ import annotations

import copy
import io
import random
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import chevron
import lxml.html
import numpy as np
import prairielearn as pl

from .backend import PrairieLearnBackend
from .config import DEFAULT_CONFIG, HarnessConfig
from .contract import PHASE_FIELDS, Phase
from .discovery import QuestionCase
from .errors import FileReferenceError, HarnessError, UnsupportedQuestion
from .file_references import (
    rendered_generated_filenames,
    rendered_static_files,
)
from .html_checks import non_gradable_answer_names, validate_declared_answers
from .metadata import default_preferences, validate_question_metadata
from .server import ServerModule


@dataclass(frozen=True, slots=True)
class LifecycleResult:
    seed: int
    answer_names: tuple[str, ...]
    raw_submitted_answers: dict[str, Any]
    submitted_answers: dict[str, Any]
    partial_scores: dict[str, Any]
    score: float
    question_html: str
    answer_html: str | None
    submission_html: str


@dataclass(frozen=True, slots=True)
class RefactorSnapshot:
    """Values observed during one reproducible pre-submission lifecycle."""

    seed: int
    generated_params: dict[str, Any]
    generated_correct_answers: dict[str, Any]
    prepared_params: dict[str, Any]
    prepared_correct_answers: dict[str, Any]
    question_html: str
    answer_html: str | None


type LifecycleCheck = Literal[
    "generate", "prepare", "references", "render", "grade", "snapshot"
]


class _MustacheObject(dict[str, Any]):
    def __bool__(self) -> bool:
        return True

    def __str__(self) -> str:
        return "[object Object]"


class _MustacheArray(list[Any]):
    def __str__(self) -> str:
        return ",".join("" if item is None else str(item) for item in self)


class _MustacheBoolean:
    def __init__(self, value: bool) -> None:
        self.value = value

    def __bool__(self) -> bool:
        return self.value

    def __str__(self) -> str:
        return "true" if self.value else "false"

    def __eq__(self, other: object) -> bool:
        # Chevron special-cases values equal to False when interpolating.
        return isinstance(other, (bool, int)) and self.value == other


def _mustache_view(value: Any) -> Any:
    if isinstance(value, bool):
        return _MustacheBoolean(value)
    if isinstance(value, dict):
        return _MustacheObject(
            {key: _mustache_view(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return _MustacheArray(_mustache_view(item) for item in value)
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return int(value)
    return value


class ReferencePrerequisiteError(Exception):
    """A lifecycle failure encountered while checking references."""

    def __init__(
        self, method: Literal["generate", "prepare", "render"], cause: Exception
    ):
        super().__init__(str(cause))
        self.method = method
        self.cause = cause


class SnapshotPhaseError(Exception):
    """Preserve the failing phase for watch-mode expected-error rules."""

    def __init__(self, method: str, cause: Exception) -> None:
        super().__init__(str(cause))
        self.method = method
        self.cause = cause


# Standard MathML and SVG names are not PrairieLearn element references.
_STANDARD_HYPHENATED_TAGS = frozenset(
    {
        "annotation-xml",
        "color-profile",
        "font-face",
        "font-face-format",
        "font-face-name",
        "font-face-src",
        "font-face-uri",
        "missing-glyph",
        "math-field",
    }
)


def _aggregate_score(data: dict[str, Any], partial_credit: bool) -> None:
    parts = data["partial_scores"]
    if partial_credit:
        total_weight = 0.0
        weighted_score = 0.0
        for name, value in parts.items():
            if not isinstance(value, dict):
                raise HarnessError(f"partial_scores[{name!r}] must be an object")
            score = value.get("score")
            weight = value.get("weight", 1)
            if not isinstance(score, (int, float)) or isinstance(score, bool):
                raise HarnessError(f"partial_scores[{name!r}].score must be numeric")
            if not isinstance(weight, (int, float)) or isinstance(weight, bool):
                raise HarnessError(f"partial_scores[{name!r}].weight must be numeric")
            total_weight += float(weight)
            weighted_score += float(weight) * float(score)
        data["score"] = weighted_score / (total_weight or 1)
    else:
        data["score"] = float(
            bool(parts)
            and all(
                isinstance(part, dict)
                and isinstance(part.get("score"), (int, float))
                and not isinstance(part.get("score"), bool)
                and float(part["score"]) >= 1
                for part in parts.values()
            )
        )


def _associated_answer_name(raw_name: str, answer_names: tuple[str, ...]) -> str | None:
    if raw_name in answer_names:
        return raw_name
    return max(
        (
            answer_name
            for answer_name in answer_names
            if raw_name.startswith((f"{answer_name}-", f"{answer_name}."))
        ),
        key=len,
        default=None,
    )


def _assert_test_submission_coverage(
    data: dict[str, Any], answer_names: tuple[str, ...]
) -> None:
    raw_submitted_answers = data["raw_submitted_answers"]
    missing: list[str] = []
    not_full: list[str] = []
    for name in answer_names:
        has_raw_submission = any(
            _associated_answer_name(raw_name, answer_names) == name
            and raw_value is not None
            for raw_name, raw_value in raw_submitted_answers.items()
        )
        partial_score = data["partial_scores"].get(name)
        score = partial_score.get("score") if isinstance(partial_score, dict) else None
        if not has_raw_submission or score is None:
            missing.append(name)
            continue
        has_full_partial_score = (
            isinstance(score, (int, float))
            and not isinstance(score, bool)
            and float(score) == 1
        )
        if not has_full_partial_score:
            details = [f"score={score!r}", "expected 1"]
            if (
                isinstance(partial_score, dict)
                and partial_score.get("feedback") is not None
            ):
                details.append(f"feedback={partial_score['feedback']!r}")
            if data["feedback"].get(name) is not None:
                details.append(f"question feedback={data['feedback'][name]!r}")
            not_full.append(f"{name} ({', '.join(details)})")

    messages: list[str] = []
    if missing:
        messages.append(
            "correct test phase did not provide complete submissions for: "
            + ", ".join(missing)
            + ". Implement test(element_html, data) in the owning element or "
            "test(data) in question server.py; populate raw_submitted_answers "
            "with the answer name or namespaced child keys and provide "
            "expected grading results in partial_scores"
        )
    if not_full:
        messages.append(
            "correct test submissions did not receive full credit: "
            + "; ".join(not_full)
        )
    if messages:
        raise HarnessError("\n".join(messages))


def _assert_full_credit(data: dict[str, Any], answer_names: tuple[str, ...]) -> None:
    if data["format_errors"]:
        raise HarnessError(
            f"correct submission has format errors: {data['format_errors']!r}"
        )
    if not data["gradable"]:
        raise HarnessError("correct submission was marked ungradable")
    if float(data["score"]) != 1:
        raise HarnessError(
            f"correct submission received score {data['score']!r}, expected 1"
        )
    submitted_answers = data["submitted_answers"]
    unparsed: list[str] = []
    for raw_name in data["raw_submitted_answers"]:
        parent_name = _associated_answer_name(raw_name, answer_names)
        if parent_name is None:
            continue
        if (
            submitted_answers.get(raw_name) is None
            and submitted_answers.get(parent_name) is None
        ):
            unparsed.append(raw_name)
    if unparsed:
        raise HarnessError(
            "raw submission fields did not parse successfully: " + ", ".join(unparsed)
        )
    missing = [name for name in answer_names if name not in data["partial_scores"]]
    if missing:
        raise HarnessError(
            "declared answers have no partial score: " + ", ".join(missing)
        )
    not_full = [
        name
        for name in answer_names
        if not isinstance(data["partial_scores"][name], dict)
        or data["partial_scores"][name].get("score") != 1
    ]
    if not_full:
        raise HarnessError(
            "declared answers did not receive full credit: " + ", ".join(not_full)
        )


class QuestionHarness:
    def __init__(
        self,
        question: QuestionCase | str | Path,
        backend: PrairieLearnBackend,
        *,
        course_root: str | Path | None = None,
        config: HarnessConfig = DEFAULT_CONFIG,
    ) -> None:
        if isinstance(question, QuestionCase):
            self.question = question
        else:
            root = Path(course_root or backend.course_root).resolve()
            directory = Path(question)
            if not directory.is_absolute():
                directory = root / directory
            if directory.name == "info.json":
                directory = directory.parent
            self.question = QuestionCase(directory.resolve(), root)
        self.backend = backend
        self.config = config

    def _options(self) -> dict[str, Any]:
        directory = self.question.directory
        root = self.question.course_root
        return {
            "question_path": str(directory),
            "client_files_question_path": str(directory / "clientFilesQuestion"),
            "client_files_course_path": str(root / "clientFilesCourse"),
            "server_files_course_path": str(root / "serverFilesCourse"),
            "course_extensions_path": str(root / "elementExtensions"),
            "client_files_question_url": "/clientFilesQuestion",
            "client_files_course_url": "/clientFilesCourse",
            "client_files_question_dynamic_url": "/generatedFilesQuestion",
            "course_element_files_url": "/courseElements",
            "course_element_extension_files_url": "/courseElementExtensions",
            "submission_files_url": "/submissionFiles",
            "variant_id": 1,
            "external_image_capture_url": "/externalImageCapture",
            "base_url": "/pl",
            "workspace_url": None,
            "user": None,
            "group": None,
        }

    def _base(self, seed: int, preferences: dict[str, Any]) -> dict[str, Any]:
        return {
            "params": {},
            "correct_answers": {},
            "variant_seed": seed,
            "options": self._options(),
            "preferences": preferences,
        }

    @staticmethod
    def _phase_data(
        phase: Phase,
        base: dict[str, Any],
        **overrides: Any,
    ) -> dict[str, Any]:
        fields = PHASE_FIELDS[phase]
        defaults: dict[str, Any] = {
            "answers_names": {},
            "submitted_answers": {},
            "format_errors": {},
            "raw_submitted_answers": {},
            "partial_scores": {},
            "score": 0.0,
            "feedback": {},
            "gradable": True,
            "editable": True,
            "manual_grading": False,
            "ai_grading": False,
            "panel": "question",
            "correct_answer_shown": False,
            "num_valid_submissions": 0,
            "test_type": "correct",
            "filename": "__prairielearn_e2e_sentinel__",
        }
        result: dict[str, Any] = {}
        for name in fields:
            if name in overrides:
                value = overrides[name]
            elif name in base:
                value = base[name]
            else:
                value = defaults[name]
            result[name] = copy.deepcopy(value)
        return result

    @staticmethod
    def _template(source: str, data: dict[str, Any]) -> str:
        try:
            return chevron.render(source, _mustache_view(data))
        except Exception as exc:
            raise HarnessError(
                f"question.html Mustache rendering failed: {exc}"
            ) from exc

    def _process(
        self,
        phase: Phase,
        source: str,
        data: dict[str, Any],
        seed: int,
    ) -> tuple[Any, set[str]]:
        html = self._template(source, data)
        random.seed(seed)
        np.random.seed(seed)
        result, processed = self.backend.process(phase, html, data)
        random.seed(seed)
        np.random.seed(seed)
        server = ServerModule(
            self.question.directory / "server.py", self.question.course_root
        )
        if phase == "render":
            assert isinstance(result, str)
            result = server.invoke("render", data, result)
        elif phase == "file":
            server_result = server.invoke("file", data)
            if self._file_has_content(result) and self._file_has_content(server_result):
                raise HarnessError(
                    "file: server.py attempted to overwrite nonempty element file data"
                )
            if self._file_has_content(server_result):
                result = server_result
        else:
            server.invoke(phase, data)
        return result, processed

    @staticmethod
    def _file_has_content(value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, (str, bytes, bytearray, memoryview)):
            return bool(value)
        if isinstance(value, io.IOBase):
            position = value.tell()
            value.seek(0)
            content = value.read()
            value.seek(position)
            return bool(content)
        return True

    def _render(
        self,
        source: str,
        base: dict[str, Any],
        seed: int,
        *,
        panel: str,
        show_correct: bool,
        submission: dict[str, Any] | None = None,
    ) -> str:
        state = self._render_data(
            base, panel=panel, show_correct=show_correct, submission=submission
        )
        rendered, _ = self._process("render", source, state, seed)
        assert isinstance(rendered, str)
        unresolved = self.backend.unresolved_elements(rendered)
        if unresolved:
            raise HarnessError(
                f"{panel} panel contains unresolved registered elements: "
                + ", ".join(sorted(unresolved))
            )
        return rendered

    def _render_data(
        self,
        base: dict[str, Any],
        *,
        panel: str,
        show_correct: bool,
        submission: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._phase_data(
            "render",
            base,
            **(submission or {}),
            panel=panel,
            correct_answer_shown=show_correct,
            editable=panel == "question",
            num_valid_submissions=1 if submission is not None else 0,
        )

    def _check_references(
        self,
        source: str,
        base: dict[str, Any],
        *,
        seed: int,
        show_correct: bool,
    ) -> dict[str, str]:
        panels = ("question", "answer") if show_correct else ("question",)
        rendered_contexts: dict[str, str] = {}
        for panel in panels:
            try:
                rendered_contexts[panel] = self._render(
                    source,
                    base,
                    seed,
                    panel=panel,
                    show_correct=show_correct,
                )
            except Exception as exc:
                exc.add_note(
                    f"{self.question.directory / 'question.html'}: seed {seed}, "
                    f"{panel} panel render"
                )
                raise ReferencePrerequisiteError("render", exc) from exc
        self._check_static_files(rendered_contexts, base, seed)
        self._check_rendered_references(rendered_contexts, seed)
        return rendered_contexts

    def _check_rendered_references(self, contexts: dict[str, str], seed: int) -> None:
        allowed = {
            **self.config.allowed_unregistered_elements,
            **self.question.e2e_config().allowed_unregistered_elements,
        }
        missing: dict[str, set[str]] = {}
        for context, html in contexts.items():
            for fragment in lxml.html.fragments_fromstring(html):
                if isinstance(fragment, str):
                    continue
                for element in fragment.iter():
                    tag = element.tag
                    if (
                        isinstance(tag, str)
                        and "-" in tag
                        and tag not in _STANDARD_HYPHENATED_TAGS
                        and tag not in self.backend.elements
                        and tag not in allowed
                    ):
                        missing.setdefault(tag, set()).add(context)
        if missing:
            order = ("question", "answer", "submission")
            details = ", ".join(
                f"<{tag}> ({', '.join(panel for panel in order if panel in missing[tag])})"
                for tag in sorted(missing)
            )
            raise HarnessError(
                f"{self.question.directory / 'question.html'}: seed {seed} "
                f"references unregistered elements: {details}"
            )

    def _check_static_files(
        self,
        rendered_contexts: dict[str, str],
        base: dict[str, Any],
        seed: int,
    ) -> None:
        missing: dict[tuple[str, Path], set[str]] = {}
        for context, rendered in rendered_contexts.items():
            for reference in rendered_static_files(rendered, base["options"]):
                if (
                    not reference.path.is_relative_to(reference.root)
                    or not reference.path.is_file()
                ):
                    missing.setdefault((reference.url, reference.path), set()).add(
                        context
                    )
        if not missing:
            return
        details = []
        for (url, path), panels in sorted(
            missing.items(), key=lambda item: tuple(str(part) for part in item[0])
        ):
            seen_in = ", ".join(
                context
                for context in ("question", "answer", "submission")
                if context in panels
            )
            details.append(f"{url!r} ({seen_in}; expected {path})")
        raise HarnessError(
            f"{self.question.directory / 'question.html'}: seed {seed} "
            "references missing rendered static files: " + "; ".join(details)
        )

    def _request_file(
        self,
        source: str,
        base: dict[str, Any],
        server: ServerModule,
        filename: str,
        *,
        seed: int,
        panels: tuple[str, ...] = (),
        submission: dict[str, Any] | None = None,
        required: bool = False,
    ) -> bool:
        state = self._phase_data(
            "file",
            base,
            **(submission or {}),
            filename=filename,
            num_valid_submissions=1 if submission is not None else 0,
        )
        try:
            result, _ = self._process("file", source, state, seed)
        except Exception as exc:
            exc.add_note(
                f"{self.question.directory / 'question.html'}: seed {seed}, "
                f"{', '.join(panels) or 'grade'} panel, generated file {filename!r}"
            )
            raise
        if required and not self._file_has_content(result):
            raise FileReferenceError(
                f"{self.question.directory / 'question.html'}: seed {seed}, "
                f"{', '.join(panels)} panel references generated file {filename!r}, "
                "but file(data) returned no content for that filename; "
                "define file(data) in server.py or the owning element and return file data",
                file_hook_defined=server.has_hook("file"),
            )
        return self._file_has_content(result)

    def _check_dynamic_files(
        self,
        source: str,
        rendered_contexts: dict[str, str],
        base: dict[str, Any],
        server: ServerModule,
        *,
        seed: int,
        show_correct: bool,
    ) -> None:
        requested: dict[str, set[str]] = {}
        panels = ("question", "answer") if show_correct else ("question",)
        for panel in panels:
            for filename in rendered_generated_filenames(
                rendered_contexts[panel], base["options"]
            ):
                if not filename:
                    raise HarnessError(
                        f"{self.question.directory / 'question.html'}: seed {seed}, "
                        f"{panel} panel generated file URL has an empty filename"
                    )
                requested.setdefault(filename, set()).add(panel)
        for filename, file_panels in sorted(requested.items()):
            self._request_file(
                source,
                base,
                server,
                filename,
                seed=seed,
                panels=tuple(sorted(file_panels)),
                required=True,
            )

    def _check_submission_dynamic_files(
        self,
        source: str,
        rendered: str,
        base: dict[str, Any],
        server: ServerModule,
        submission: dict[str, Any],
        *,
        seed: int,
    ) -> set[str]:
        filenames = set(rendered_generated_filenames(rendered, base["options"]))
        if "" in filenames:
            raise HarnessError(
                f"{self.question.directory / 'question.html'}: seed {seed}, "
                "submission panel generated file URL has an empty filename"
            )
        for filename in sorted(filenames):
            self._request_file(
                source,
                base,
                server,
                filename,
                seed=seed,
                panels=("submission",),
                submission=submission,
                required=True,
            )
        return filenames

    @staticmethod
    def _dynamic_filenames(html: str) -> tuple[str, ...]:
        fragments = lxml.html.fragments_fromstring(html)
        result: set[str] = set()
        for fragment in fragments:
            if isinstance(fragment, str):
                continue
            for element in fragment.xpath('//*[@type="dynamic"]'):
                filename = pl.get_string_attrib(element, "file-name", None)
                if filename:
                    result.add(filename)
        return tuple(sorted(result))

    def _run(
        self, seed: int, through: LifecycleCheck, *, check_references: bool = True
    ) -> LifecycleResult | RefactorSnapshot | None:
        python_state = random.getstate()
        numpy_state = np.random.get_state()
        reference_prerequisite: Literal["generate", "prepare"] | None = "generate"
        snapshot_phase = "generate"
        try:
            metadata = validate_question_metadata(
                self.question.info_path, self.question.course_root
            )
            if metadata.get("type") != "v3":
                raise UnsupportedQuestion(
                    f"{self.question.qid}: only v3 questions are supported"
                )
            question_html = self.question.directory / "question.html"
            if not question_html.is_file():
                raise HarnessError(
                    f"{question_html}: v3 questions require question.html"
                )
            source = question_html.read_text(encoding="utf-8")
            if re.search(r"<\s*markdown(?:\s|>)", source, flags=re.IGNORECASE):
                raise HarnessError(
                    f"{question_html}: <markdown> needs PrairieLearn's TypeScript preprocessor"
                )

            random.seed(seed)
            np.random.seed(seed)
            server = ServerModule(
                self.question.directory / "server.py", self.question.course_root
            )
            preferences = default_preferences(metadata)
            base = self._base(seed, preferences)

            generate = self._phase_data("generate", base)
            server.invoke("generate", generate)
            generated_params = copy.deepcopy(generate["params"])
            generated_correct_answers = copy.deepcopy(generate["correct_answers"])
            base.update(
                params=generate["params"], correct_answers=generate["correct_answers"]
            )
            if through == "generate":
                return None

            reference_prerequisite = "prepare"
            snapshot_phase = "prepare"
            prepare = self._phase_data("prepare", base)
            prepared_html = self._template(source, prepare)
            try:
                self._process("prepare", source, prepare, seed)
            except Exception as exc:
                exc.add_note(f"{question_html}: seed {seed}, prepare phase")
                raise
            base.update(
                params=prepare["params"], correct_answers=prepare["correct_answers"]
            )
            prepared_params = copy.deepcopy(base["params"])
            prepared_correct_answers = copy.deepcopy(base["correct_answers"])
            if through == "prepare":
                return None

            reference_prerequisite = None
            snapshot_phase = "render"
            show_correct = metadata.get("showCorrectAnswer", True)
            if through == "references":
                rendered_contexts = self._check_references(
                    source,
                    base,
                    seed=seed,
                    show_correct=show_correct,
                )
                self._check_dynamic_files(
                    source,
                    rendered_contexts,
                    base,
                    server,
                    seed=seed,
                    show_correct=show_correct,
                )
                return None
            answer_names = validate_declared_answers(
                prepared_html, base["correct_answers"], show_correct, self.config
            )
            tested_answer_names = tuple(
                name
                for name in answer_names
                if name not in non_gradable_answer_names(prepared_html, self.config)
            )
            rendered_question = self._render(
                source, base, seed, panel="question", show_correct=show_correct
            )
            rendered_answer = (
                self._render(
                    source, base, seed, panel="answer", show_correct=show_correct
                )
                if show_correct
                else None
            )
            if through == "snapshot":
                if check_references:
                    snapshot_phase = "references"
                    panels = {"question": rendered_question}
                    if rendered_answer is not None:
                        panels["answer"] = rendered_answer
                    self._check_static_files(panels, base, seed)
                    self._check_rendered_references(panels, seed)
                    self._check_dynamic_files(
                        source,
                        panels,
                        base,
                        server,
                        seed=seed,
                        show_correct=show_correct,
                    )
                return RefactorSnapshot(
                    seed=seed,
                    generated_params=generated_params,
                    generated_correct_answers=generated_correct_answers,
                    prepared_params=prepared_params,
                    prepared_correct_answers=prepared_correct_answers,
                    question_html=rendered_question,
                    answer_html=rendered_answer,
                )
            if through == "render":
                return None

            test = self._phase_data("test", base, test_type="correct")
            self._process("test", source, test, seed)
            _aggregate_score(test, metadata.get("partialCredit", True))
            _assert_test_submission_coverage(test, tested_answer_names)

            parse = self._phase_data(
                "parse",
                base,
                raw_submitted_answers=test["raw_submitted_answers"],
                submitted_answers=test["raw_submitted_answers"],
                format_errors=test["format_errors"],
                feedback=test["feedback"],
                gradable=test["gradable"],
            )
            self._process("parse", source, parse, seed)
            if parse["format_errors"]:
                parse["gradable"] = False

            grade = self._phase_data(
                "grade",
                base,
                params=parse["params"],
                correct_answers=parse["correct_answers"],
                submitted_answers=parse["submitted_answers"],
                raw_submitted_answers=parse["raw_submitted_answers"],
                format_errors=parse["format_errors"],
                feedback=parse["feedback"],
                gradable=parse["gradable"],
                partial_scores=test["partial_scores"],
                score=test["score"],
            )
            self._process("grade", source, grade, seed)
            if grade["format_errors"]:
                grade["gradable"] = False
            _aggregate_score(grade, metadata.get("partialCredit", True))
            _assert_full_credit(grade, tested_answer_names)

            graded_base = {
                **base,
                "params": grade["params"],
                "correct_answers": grade["correct_answers"],
            }

            submission = {
                name: grade[name]
                for name in (
                    "submitted_answers",
                    "format_errors",
                    "raw_submitted_answers",
                    "partial_scores",
                    "score",
                    "feedback",
                )
            }
            try:
                rendered_submission = self._render(
                    source,
                    graded_base,
                    seed,
                    panel="submission",
                    show_correct=show_correct,
                    submission=submission,
                )
            except Exception as exc:
                exc.add_note(f"{question_html}: seed {seed}, submission panel render")
                raise
            checked_submission_files: set[str] = set()
            check_references = self.question.e2e_skip_reason("references") is None
            if check_references:
                self._check_static_files(
                    {"submission": rendered_submission}, graded_base, seed
                )
                self._check_rendered_references(
                    {"submission": rendered_submission}, seed
                )
                checked_submission_files = self._check_submission_dynamic_files(
                    source,
                    rendered_submission,
                    graded_base,
                    server,
                    submission,
                    seed=seed,
                )

            rendered_filenames = set(
                rendered_generated_filenames(rendered_question, base["options"])
            )
            if rendered_answer is not None:
                rendered_filenames.update(
                    rendered_generated_filenames(rendered_answer, base["options"])
                )
            rendered_filenames.update(
                rendered_generated_filenames(
                    rendered_submission, graded_base["options"]
                )
            )
            prepared_render_html = self._template(source, graded_base)
            filenames = (
                set(self._dynamic_filenames(prepared_render_html)) | rendered_filenames
            )
            for filename in sorted(filenames):
                if filename in checked_submission_files:
                    continue
                if filename in rendered_filenames:
                    self._request_file(
                        source,
                        graded_base,
                        server,
                        filename,
                        seed=seed,
                        submission=submission,
                    )
                    continue
                try:
                    generated = self._request_file(
                        source,
                        graded_base,
                        server,
                        filename,
                        seed=seed,
                        submission=submission,
                    )
                except HarnessError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the hook may reject an unknown name
                    warnings.warn(
                        f"{question_html}: seed {seed}, unreferenced generated file "
                        f"{filename!r} could not be checked: {exc}",
                        UserWarning,
                        stacklevel=2,
                    )
                    continue
                if generated:
                    warnings.warn(
                        f"{question_html}: seed {seed}, generated file "
                        f"{filename!r} is not referenced by a rendered panel",
                        UserWarning,
                        stacklevel=2,
                    )
            if (
                not filenames
                and not checked_submission_files
                and not rendered_filenames
            ):
                try:
                    generated = self._request_file(
                        source,
                        graded_base,
                        server,
                        "__prairielearn_e2e_sentinel__",
                        seed=seed,
                        submission=submission,
                    )
                except HarnessError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the hook may reject an unknown name
                    warnings.warn(
                        f"{question_html}: seed {seed}, unreferenced file(data) "
                        f"probe failed: {exc}",
                        UserWarning,
                        stacklevel=2,
                    )
                    generated = False
                if generated:
                    warnings.warn(
                        f"{question_html}: seed {seed}, file(data) returned content "
                        "although no generated file is referenced by a rendered panel",
                        UserWarning,
                        stacklevel=2,
                    )

            return LifecycleResult(
                seed=seed,
                answer_names=answer_names,
                raw_submitted_answers=copy.deepcopy(grade["raw_submitted_answers"]),
                submitted_answers=copy.deepcopy(grade["submitted_answers"]),
                partial_scores=copy.deepcopy(grade["partial_scores"]),
                score=float(grade["score"]),
                question_html=rendered_question,
                answer_html=rendered_answer,
                submission_html=rendered_submission,
            )
        except Exception as exc:
            if through == "snapshot" and not isinstance(exc, UnsupportedQuestion):
                raise SnapshotPhaseError(snapshot_phase, exc) from exc
            if (
                through == "references"
                and reference_prerequisite is not None
                and not isinstance(exc, UnsupportedQuestion)
            ):
                raise ReferencePrerequisiteError(reference_prerequisite, exc) from exc
            raise
        finally:
            random.setstate(python_state)
            np.random.set_state(numpy_state)

    def run_generate(self, seed: int) -> None:
        self._run(seed, "generate")

    def run_prepare(self, seed: int) -> None:
        self._run(seed, "prepare")

    def run_references(self, seed: int) -> None:
        self._run(seed, "references")

    def run_render(self, seed: int) -> None:
        self._run(seed, "render")

    def run_grade(self, seed: int) -> LifecycleResult:
        result = self._run(seed, "grade")
        assert isinstance(result, LifecycleResult)
        return result

    def run_variant(self, seed: int) -> LifecycleResult:
        """Run the complete lifecycle (compatibility alias for ``run_grade``)."""
        return self.run_grade(seed)

    def run_refactor_snapshot(
        self, seed: int, *, check_references: bool = True
    ) -> RefactorSnapshot:
        result = self._run(seed, "snapshot", check_references=check_references)
        assert isinstance(result, RefactorSnapshot)
        return result
