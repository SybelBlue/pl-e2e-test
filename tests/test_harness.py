from __future__ import annotations

import random
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from prairielearn.internal.traverse import traverse_and_replace

from prairielearn_e2e import HarnessConfig, PrairieLearnBackend, QuestionHarness
from prairielearn_e2e.contract import Phase, validate_serializable
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.harness import _associated_answer_name


class RecordingBackend:
    def __init__(self) -> None:
        self.phases: list[Phase] = []
        self.elements: dict[str, object] = {}

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        self.phases.append(phase)
        return (html if phase == "render" else None), set()

    def unresolved_elements(self, html: str) -> set[str]:
        return set()


class OwningElementBackend(RecordingBackend):
    def __init__(self) -> None:
        super().__init__()
        self.elements = {
            "pl-multiple-choice": object(),
            "pl-code": object(),
            "course-widget": object(),
        }

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        result = super().process(phase, html, data)
        if phase != "render":
            return result

        def replace(element: Any) -> Any:
            if element.tag == "pl-multiple-choice":
                return "<fieldset><label>A</label></fieldset>"
            if element.tag == "pl-code":
                return "<pre>&lt;my-tag&gt;&lt;/my-tag&gt;</pre>"
            if element.tag == "course-widget":
                return "<div>Course widget</div>"
            return element

        return traverse_and_replace(html, replace), set()


class BoundaryBackend(RecordingBackend):
    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        result = super().process(phase, html, data)
        if phase == "prepare":
            assert data["params"]["from_server"] == [[1], [2]]
            data["params"]["from_element"] = ([3], [4])
        validate_serializable(data, phase)
        return result


class ElementOwnedAnswerBackend(RecordingBackend):
    def __init__(self, *, null_after_parse: bool = False) -> None:
        super().__init__()
        self.null_after_parse = null_after_parse

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        result = super().process(phase, html, data)
        if phase == "test":
            data["raw_submitted_answers"]["diagram"] = '{"nodes":[1,2]}'
            data["partial_scores"]["diagram"] = {"score": 1}
        elif phase == "parse" and self.null_after_parse:
            data["submitted_answers"]["diagram"] = None
        return result


class UnassociatedFileFieldBackend(RecordingBackend):
    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        result = super().process(phase, html, data)
        if phase == "test":
            data["raw_submitted_answers"].update(
                {
                    "diagram": '{"nodes":[1,2]}',
                    "_file_transport_token": '[{"name":"notes.txt"}]',
                }
            )
            data["partial_scores"]["diagram"] = {"score": 1}
        elif phase == "parse":
            data["submitted_answers"].pop("_file_transport_token")
            data["submitted_answers"]["_files"] = [{"name": "notes.txt"}]
        return result


class CompoundAnswerBackend(RecordingBackend):
    def __init__(self, *, null_child_after_parse: bool = False) -> None:
        super().__init__()
        self.null_child_after_parse = null_child_after_parse

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        result = super().process(phase, html, data)
        if phase == "test":
            data["raw_submitted_answers"].update(
                {
                    "match-dropdown-0": "a",
                    "match-dropdown-1": "b",
                }
            )
            data["partial_scores"]["match"] = {"score": 1}
        elif phase == "parse" and self.null_child_after_parse:
            data["submitted_answers"]["match-dropdown-1"] = None
        return result


class ParentNormalizedAnswerBackend(RecordingBackend):
    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        result = super().process(phase, html, data)
        if phase == "test":
            data["raw_submitted_answers"]["ordering-input"] = '[{"id":"a"}]'
            data["partial_scores"]["ordering"] = {"score": 1}
        elif phase == "parse":
            data["submitted_answers"].pop("ordering-input")
            data["submitted_answers"]["ordering"] = [{"id": "a"}]
        return result


class DotNormalizedAnswerBackend(RecordingBackend):
    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        result = super().process(phase, html, data)
        if phase == "test":
            data["raw_submitted_answers"]["average.main"] = '{"solution":[]}'
            data["partial_scores"]["average"] = {"score": 1}
        elif phase == "parse":
            data["submitted_answers"].pop("average.main")
            data["submitted_answers"]["average"] = "def average(values): ..."
        return result


def _harness(tmp_path: Path) -> tuple[QuestionHarness, RecordingBackend]:
    schemas = tmp_path / ".prairielearn" / "schemas"
    schemas.mkdir(parents=True)
    (schemas / "infoQuestion.json").write_text("{}", encoding="utf-8")

    question = tmp_path / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text('{"type": "v3"}', encoding="utf-8")
    (question / "question.html").write_text("<p>Example</p>", encoding="utf-8")
    (question / "server.py").write_text(
        "def test(data):\n    raise RuntimeError('grading reached')\n",
        encoding="utf-8",
    )

    backend = RecordingBackend()
    harness = QuestionHarness(
        question,
        cast(PrairieLearnBackend, backend),
        course_root=tmp_path,
    )
    return harness, backend


def _answer_harness(
    tmp_path: Path,
    backend: RecordingBackend,
    *,
    html: str,
    server_source: str = "",
    selector: str,
) -> QuestionHarness:
    harness, _ = _harness(tmp_path)
    (harness.question.directory / "question.html").write_text(html, encoding="utf-8")
    (harness.question.directory / "server.py").write_text(
        server_source, encoding="utf-8"
    )
    backend.elements[selector] = object()
    return QuestionHarness(
        harness.question,
        cast(PrairieLearnBackend, backend),
        config=HarnessConfig(element_solution_answer_selectors=(selector,)),
    )


@pytest.mark.parametrize(
    ("method_name", "expected_phases"),
    [
        ("run_generate", []),
        ("run_prepare", ["prepare"]),
        ("run_references", ["prepare", "render", "render"]),
        ("run_render", ["prepare", "render", "render"]),
    ],
)
def test_phase_checks_stop_before_grading(
    tmp_path: Path, method_name: str, expected_phases: list[Phase]
) -> None:
    harness, backend = _harness(tmp_path)

    getattr(harness, method_name)(0)

    assert backend.phases == expected_phases


def test_each_python_call_reseeds_and_reloads_server(tmp_path: Path) -> None:
    harness, _ = _harness(tmp_path)
    expected_python = random.Random(17).random()
    expected_numpy = np.random.RandomState(17).random_sample()

    class SeedBackend(RecordingBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            assert random.random() == expected_python
            assert np.random.random() == expected_numpy
            return super().process(phase, html, data)

    source = (
        "import random\n"
        "import numpy as np\n"
        "import_draw = random.random()\n"
        "import_numpy_draw = np.random.random()\n"
        "counter = 0\n"
        "def generate(data):\n"
        "    global counter\n"
        "    counter += 1\n"
        "    data['params']['draw'] = import_draw\n"
        "    data['params']['numpy_draw'] = import_numpy_draw\n"
        "def prepare(data):\n"
        "    assert counter == 0\n"
        "    assert data['params']['draw'] == import_draw\n"
        "    assert data['params']['numpy_draw'] == import_numpy_draw\n"
        "def render(data, html):\n"
        "    assert counter == 0\n"
        "    assert data['params']['draw'] == import_draw\n"
        "    return html\n"
    )
    (harness.question.directory / "server.py").write_text(source, encoding="utf-8")
    seeded = SeedBackend()
    fresh_harness = QuestionHarness(
        harness.question, cast(PrairieLearnBackend, seeded), course_root=tmp_path
    )

    fresh_harness.run_render(17)

    assert seeded.phases == ["prepare", "render", "render"]


def test_mustache_uses_javascript_boolean_and_object_rules() -> None:
    template = (
        "{{params.enabled}}/{{params.disabled}}/{{params.empty}}"
        "/{{params.items}}/{{params.score}}"
        "{{#params.empty}}/shown{{/params.empty}}"
        "{{^params.empty}}/hidden{{/params.empty}}"
        "{{#params.disabled}}/wrong{{/params.disabled}}"
    )
    data = {
        "params": {
            "enabled": True,
            "disabled": False,
            "empty": {},
            "items": [True, None, {}],
            "score": 3.0,
        }
    }

    assert QuestionHarness._template(template, data) == (
        "true/false/[object Object]/true,,[object Object]/3/shown"
    )


def test_references_check_uses_seed_and_pre_submission_panels(tmp_path: Path) -> None:
    harness, backend = _harness(tmp_path)
    backend.elements = {"pl-known": object(), "course-widget": object()}
    (harness.question.directory / "question.html").write_text(
        "<pl-known/><course-widget/><p>ordinary HTML</p>"
        "<math><annotation-xml/></math><svg><font-face/></svg>"
        "<!-- <pl-commented/> -->"
        '<script>const sample = "<pl-script/>";</script>'
        "{{#params.variant}}<pl-variant/>{{/params.variant}}"
        "{{#panel}}<x-{{panel}}/>{{/panel}}",
        encoding="utf-8",
    )
    (harness.question.directory / "server.py").write_text(
        "def generate(data):\n"
        "    data['params']['variant'] = data['variant_seed'] == 1\n",
        encoding="utf-8",
    )

    with pytest.raises(HarnessError) as first:
        harness.run_references(0)
    message = str(first.value)
    assert "seed 0" in message
    assert "<pl-variant>" not in message
    assert "<pl-commented>" not in message
    assert "<pl-script>" not in message
    assert "<annotation-xml>" not in message
    assert "<font-face>" not in message
    assert "<x-question> (question)" in message
    assert "<x-answer> (answer)" in message
    assert "<x-submission>" not in message
    assert backend.phases == ["prepare", "render", "render"]

    with pytest.raises(HarnessError) as second:
        harness.run_references(1)
    assert "<pl-variant> (question, answer)" in str(second.value)


def test_references_check_merges_course_and_question_exceptions(tmp_path: Path) -> None:
    harness, backend = _harness(tmp_path)
    (harness.question.directory / "question.html").write_text(
        "<x-course/><x-local/><pl-missing/>", encoding="utf-8"
    )
    (harness.question.directory / ".question-e2e.json").write_text(
        '{"allowed_unregistered_elements":{"x-local":"browser component"}}',
        encoding="utf-8",
    )
    configured = QuestionHarness(
        harness.question,
        cast(PrairieLearnBackend, backend),
        config=HarnessConfig(
            allowed_unregistered_elements={"x-course": "browser component"}
        ),
    )

    with pytest.raises(HarnessError) as error:
        configured.run_references(0)
    assert "<pl-missing>" in str(error.value)
    assert "<x-course>" not in str(error.value)
    assert "<x-local>" not in str(error.value)


def test_references_check_omits_answer_panel_when_disabled(tmp_path: Path) -> None:
    harness, _ = _harness(tmp_path)
    (harness.question.directory / "info.json").write_text(
        '{"type":"v3","showCorrectAnswer":false}', encoding="utf-8"
    )
    (harness.question.directory / "question.html").write_text(
        "{{#panel}}<x-{{panel}}/>{{/panel}}", encoding="utf-8"
    )

    with pytest.raises(HarnessError) as error:
        harness.run_references(0)
    assert "<x-question>" in str(error.value)
    assert "<x-submission>" not in str(error.value)
    assert "<x-answer>" not in str(error.value)


def test_submission_references_wait_for_graded_answers(
    tmp_path: Path,
) -> None:
    harness, _ = _harness(tmp_path)
    (harness.question.directory / "server.py").write_text(
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'answer'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n",
        encoding="utf-8",
    )

    class SubmissionBackend(RecordingBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            if phase == "render" and data["panel"] == "submission":
                assert data["num_valid_submissions"] == 1
                assert data["submitted_answers"]["x"] == "answer"
            return super().process(phase, html, data)

    backend = SubmissionBackend()
    checked = QuestionHarness(harness.question, cast(PrairieLearnBackend, backend))
    checked.run_references(0)
    assert backend.phases == ["prepare", "render", "render"]
    checked.run_grade(0)


def test_submission_reference_tags_are_checked_in_grade(tmp_path: Path) -> None:
    harness, _ = _harness(tmp_path)
    (harness.question.directory / "question.html").write_text(
        "{{#panel}}{{#submitted_answers.x}}<x-submission/>{{/submitted_answers.x}}"
        "{{/panel}}",
        encoding="utf-8",
    )
    (harness.question.directory / "server.py").write_text(
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'answer'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n",
        encoding="utf-8",
    )
    harness.run_references(0)
    with pytest.raises(HarnessError, match="<x-submission> \\(submission\\)"):
        harness.run_grade(0)


def test_references_accepts_math_field_emitted_by_symbolic_input(
    tmp_path: Path,
) -> None:
    harness, _ = _harness(tmp_path)
    (harness.question.directory / "question.html").write_text(
        '<pl-symbolic-input answers-name="a" formula-editor="true"/>',
        encoding="utf-8",
    )

    class FormulaBackend(RecordingBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            result = super().process(phase, html, data)
            if phase == "render":
                return "<math-field></math-field>", set()
            return result

    checked = QuestionHarness(
        harness.question, cast(PrairieLearnBackend, FormulaBackend())
    )
    checked.run_references(0)


def test_references_check_respects_element_owned_children_and_code(
    tmp_path: Path,
) -> None:
    harness, _ = _harness(tmp_path)
    backend = OwningElementBackend()
    (harness.question.directory / "question.html").write_text(
        '<pl-multiple-choice answers-name="q">'
        '<pl-answer correct="true">A</pl-answer>'
        "</pl-multiple-choice>"
        '<pl-code language="html"><my-tag></my-tag></pl-code>'
        "<course-widget><course-option>Choice</course-option></course-widget>",
        encoding="utf-8",
    )
    checked = QuestionHarness(harness.question, cast(PrairieLearnBackend, backend))

    checked.run_references(0)

    assert backend.phases == ["prepare", "render", "render"]

    with (harness.question.directory / "question.html").open(
        "a", encoding="utf-8"
    ) as stream:
        stream.write("<pl-unregistered/>")
    with pytest.raises(HarnessError, match="<pl-unregistered>"):
        checked.run_references(0)


def test_json_boundaries_normalize_data_between_lifecycle_steps(
    tmp_path: Path,
) -> None:
    backend = BoundaryBackend()
    harness = _answer_harness(
        tmp_path,
        backend,
        html="<p>Example</p>",
        selector="custom-answer",
        server_source=(
            "def generate(data):\n"
            "    data['params']['from_server'] = ([1], [2])\n"
            "def prepare(data):\n"
            "    assert data['params']['from_server'] == [[1], [2]]\n"
            "    assert data['params']['from_element'] == [[3], [4]]\n"
        ),
    )

    harness.run_prepare(0)


def test_grade_check_reaches_grading_hooks(tmp_path: Path) -> None:
    harness, _ = _harness(tmp_path)

    with pytest.raises(RuntimeError, match="grading reached"):
        harness.run_grade(0)


def test_custom_config_applies_to_render_and_grade(tmp_path: Path) -> None:
    harness, backend = _harness(tmp_path)
    backend.elements.update({"custom-display": object(), "custom-input": object()})
    (harness.question.directory / "question.html").write_text(
        '<custom-display answers-name="display"></custom-display>'
        '<custom-input answers-name="answer"></custom-input>'
    )
    (harness.question.directory / "server.py").write_text(
        "def test(data):\n"
        '    data["raw_submitted_answers"]["answer"] = "yes"\n'
        '    data["partial_scores"]["answer"] = {"score": 1}\n'
    )
    with pytest.raises(HarnessError, match="non-null correct answers"):
        harness.run_render(0)

    configured = QuestionHarness(
        harness.question,
        cast(PrairieLearnBackend, backend),
        config=HarnessConfig(
            element_solution_answer_selectors=("custom-input",),
            non_gradable_answer_selectors=("custom-display",),
        ),
    )
    configured.run_render(0)
    assert configured.run_grade(0).score == 1


def test_element_owned_answer_supplies_submission_without_correct_answer(
    tmp_path: Path,
) -> None:
    backend = ElementOwnedAnswerBackend()
    harness = _answer_harness(
        tmp_path,
        backend,
        html='<custom-answer answers-name="diagram"></custom-answer>',
        selector="custom-answer",
    )

    result = harness.run_grade(0)

    assert result.raw_submitted_answers == {"diagram": '{"nodes":[1,2]}'}
    assert result.submitted_answers == result.raw_submitted_answers
    assert result.partial_scores == {"diagram": {"score": 1}}


def test_unassociated_raw_file_field_does_not_require_submitted_answer(
    tmp_path: Path,
) -> None:
    harness = _answer_harness(
        tmp_path,
        UnassociatedFileFieldBackend(),
        html='<custom-answer answers-name="diagram"></custom-answer>',
        selector="custom-answer",
    )

    result = harness.run_grade(0)

    assert result.raw_submitted_answers == {
        "diagram": '{"nodes":[1,2]}',
        "_file_transport_token": '[{"name":"notes.txt"}]',
    }
    assert result.submitted_answers == {
        "diagram": '{"nodes":[1,2]}',
        "_files": [{"name": "notes.txt"}],
    }
    assert result.partial_scores == {"diagram": {"score": 1}}


def test_direct_answer_rejects_unparsed_value(tmp_path: Path) -> None:
    harness = _answer_harness(
        tmp_path,
        ElementOwnedAnswerBackend(null_after_parse=True),
        html='<custom-answer answers-name="diagram"></custom-answer>',
        selector="custom-answer",
    )

    with pytest.raises(
        HarnessError,
        match="raw submission fields did not parse successfully: diagram",
    ):
        harness.run_grade(0)


def test_question_test_hook_round_trips_structured_submission(tmp_path: Path) -> None:
    harness = _answer_harness(
        tmp_path,
        RecordingBackend(),
        html='<custom-drag answers-name="ordering"></custom-drag>',
        selector="custom-drag",
        server_source=(
            "import json\n"
            "def generate(data):\n"
            '    data["params"]["correct_order"] = ["alpha", "beta"]\n'
            "def test(data):\n"
            '    state = {"solution": data["params"]["correct_order"], "starter": []}\n'
            '    data["raw_submitted_answers"]["ordering"] = json.dumps(state)\n'
            '    data["partial_scores"]["ordering"] = {"score": 1}\n'
            "def parse(data):\n"
            '    data["submitted_answers"]["ordering"] = json.loads(\n'
            '        data["raw_submitted_answers"]["ordering"]\n'
            "    )\n"
            "def grade(data):\n"
            '    expected = {"solution": data["params"]["correct_order"], "starter": []}\n'
            '    score = int(data["submitted_answers"]["ordering"] == expected)\n'
            '    data["partial_scores"]["ordering"] = {"score": score}\n'
        ),
    )

    result = harness.run_grade(0)

    assert result.submitted_answers["ordering"] == {
        "solution": ["alpha", "beta"],
        "starter": [],
    }
    assert result.score == 1


def test_missing_test_submission_fails_before_parse_with_instructions(
    tmp_path: Path,
) -> None:
    backend = RecordingBackend()
    harness = _answer_harness(
        tmp_path,
        backend,
        html='<custom-answer answers-name="diagram"></custom-answer>',
        selector="custom-answer",
        server_source="def parse(data):\n    raise RuntimeError('parse reached')\n",
    )

    with pytest.raises(HarnessError) as exc_info:
        harness.run_grade(0)

    message = str(exc_info.value)
    assert "complete submissions for: diagram" in message
    assert "test(element_html, data)" in message
    assert "test(data) in question server.py" in message
    assert "score to 1" not in message
    assert "parse" not in backend.phases


@pytest.mark.parametrize(
    "test_body",
    [
        '    data["partial_scores"]["diagram"] = {"score": 1}\n',
        '    data["raw_submitted_answers"]["diagram"] = "{}"\n',
        (
            '    data["raw_submitted_answers"]["diagram"] = None\n'
            '    data["partial_scores"]["diagram"] = {"score": 1}\n'
        ),
    ],
)
def test_correct_test_requires_non_null_raw_value_and_parent_score(
    tmp_path: Path, test_body: str
) -> None:
    harness = _answer_harness(
        tmp_path,
        RecordingBackend(),
        html='<custom-answer answers-name="diagram"></custom-answer>',
        selector="custom-answer",
        server_source="def test(data):\n" + test_body,
    )

    with pytest.raises(
        HarnessError,
        match="correct test phase did not provide complete submissions for: diagram",
    ):
        harness.run_grade(0)


@pytest.mark.parametrize(
    ("score", "partial_feedback", "question_feedback"),
    [
        (0, None, None),
        (
            0.86,
            [
                {
                    "correct": False,
                    "feedback_text": "Check the formula and domain of the right branch.",
                }
            ],
            None,
        ),
        (0.5, "The curve does not match.", "Check the endpoints."),
    ],
)
def test_correct_test_reports_insufficient_credit_with_score_and_feedback(
    tmp_path: Path,
    score: float,
    partial_feedback: Any,
    question_feedback: str | None,
) -> None:
    backend = RecordingBackend()
    partial_score = {"score": score}
    if partial_feedback is not None:
        partial_score["feedback"] = partial_feedback
    harness = _answer_harness(
        tmp_path,
        backend,
        html='<custom-answer answers-name="diagram"></custom-answer>',
        selector="custom-answer",
        server_source=(
            "def test(data):\n"
            '    data["raw_submitted_answers"]["diagram-sketchresponse-submission"] = "{}"\n'
            f'    data["partial_scores"]["diagram"] = {partial_score!r}\n'
            f'    data["feedback"]["diagram"] = {question_feedback!r}\n'
        ),
    )

    with pytest.raises(HarnessError) as exc_info:
        harness.run_grade(0)

    message = str(exc_info.value)
    assert message.startswith("correct test submissions did not receive full credit:")
    assert f"diagram (score={score!r}, expected 1" in message
    if partial_feedback is not None:
        assert f"feedback={partial_feedback!r}" in message
    if question_feedback is not None:
        assert f"question feedback={question_feedback!r}" in message
    assert "complete submissions" not in message
    assert "Implement test" not in message
    assert "score to 1" not in message
    assert "parse" not in backend.phases
    assert "grade" not in backend.phases


def test_correct_test_reports_both_missing_submission_and_insufficient_credit(
    tmp_path: Path,
) -> None:
    harness = _answer_harness(
        tmp_path,
        RecordingBackend(),
        html=(
            '<custom-answer answers-name="missing"></custom-answer>'
            '<custom-answer answers-name="partial"></custom-answer>'
        ),
        selector="custom-answer",
        server_source=(
            "def test(data):\n"
            '    data["raw_submitted_answers"]["partial"] = "{}"\n'
            '    data["partial_scores"]["partial"] = {"score": 0.5}\n'
        ),
    )

    with pytest.raises(HarnessError) as exc_info:
        harness.run_grade(0)

    message = str(exc_info.value)
    assert "complete submissions for: missing." in message
    assert "full credit: partial (score=0.5, expected 1)" in message


def test_compound_answer_uses_parsed_children_and_parent_partial_score(
    tmp_path: Path,
) -> None:
    harness = _answer_harness(
        tmp_path,
        CompoundAnswerBackend(),
        html='<custom-match answers-name="match"></custom-match>',
        selector="custom-match",
    )

    result = harness.run_grade(0)

    assert "match" not in result.submitted_answers
    assert result.submitted_answers == {
        "match-dropdown-0": "a",
        "match-dropdown-1": "b",
    }
    assert result.partial_scores == {"match": {"score": 1}}


def test_compound_answer_rejects_unparsed_child(tmp_path: Path) -> None:
    harness = _answer_harness(
        tmp_path,
        CompoundAnswerBackend(null_child_after_parse=True),
        html='<custom-match answers-name="match"></custom-match>',
        selector="custom-match",
    )

    with pytest.raises(
        HarnessError,
        match="raw submission fields did not parse successfully: match-dropdown-1",
    ):
        harness.run_grade(0)


def test_namespaced_raw_value_can_parse_into_declared_parent(tmp_path: Path) -> None:
    harness = _answer_harness(
        tmp_path,
        ParentNormalizedAnswerBackend(),
        html='<custom-order answers-name="ordering"></custom-order>',
        selector="custom-order",
    )

    result = harness.run_grade(0)

    assert result.raw_submitted_answers == {"ordering-input": '[{"id":"a"}]'}
    assert result.submitted_answers == {"ordering": [{"id": "a"}]}


def test_dot_namespaced_raw_value_can_parse_into_declared_parent(
    tmp_path: Path,
) -> None:
    harness = _answer_harness(
        tmp_path,
        DotNormalizedAnswerBackend(),
        html='<pl-faded-parsons answers-name="average"></pl-faded-parsons>',
        selector="pl-faded-parsons",
    )

    result = harness.run_grade(0)

    assert result.raw_submitted_answers == {"average.main": '{"solution":[]}'}
    assert "average" not in result.raw_submitted_answers
    assert result.submitted_answers == {"average": "def average(values): ..."}


@pytest.mark.parametrize(
    ("raw_name", "answer_names", "expected"),
    [
        ("average", ("average",), "average"),
        ("match-dropdown-0", ("match",), "match"),
        ("average.main", ("average",), "average"),
        ("average.main", ("average", "average.main"), "average.main"),
        ("average.main-value", ("average", "average.main"), "average.main"),
        ("average_main", ("average",), None),
        ("averageish", ("average",), None),
    ],
)
def test_raw_answer_association_uses_supported_namespace_boundaries(
    raw_name: str, answer_names: tuple[str, ...], expected: str | None
) -> None:
    assert _associated_answer_name(raw_name, answer_names) == expected
