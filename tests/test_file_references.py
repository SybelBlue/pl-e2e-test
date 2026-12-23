from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import lxml.html
import pytest

from prairielearn_e2e import PrairieLearnBackend, QuestionHarness
from prairielearn_e2e.contract import Phase
from prairielearn_e2e.errors import FileReferenceError, HarnessError
from prairielearn_e2e.file_references import (
    collect_file_references,
    is_owned_child_tag,
    rendered_dynamic_filenames,
)


def _core(name: str) -> dict[str, str]:
    return {"type": "core", "name": name}


def test_builtin_static_path_rules_and_output_names(tmp_path: Path) -> None:
    question = tmp_path / "questions/example"
    options = {
        "question_path": str(question),
        "client_files_question_path": str(question / "clientFilesQuestion"),
        "client_files_course_path": str(tmp_path / "clientFilesCourse"),
        "server_files_course_path": str(tmp_path / "serverFilesCourse"),
        "course_extensions_path": str(tmp_path / "elementExtensions"),
    }
    names = (
        "pl-figure",
        "pl-file-download",
        "pl-code",
        "pl-graph",
        "pl-file-editor",
        "pl-rich-text-editor",
        "pl-excalidraw",
        "pl-xss-safe",
        "pl-template",
        "pl-prairiedraw-figure",
    )
    elements = {name: _core(name) for name in names}
    elements["pl_figure"] = elements["pl-figure"]
    html = (
        '<pl_figure file-name="diagram.png"/>'
        '<pl-file-download file-name="data.csv" directory="clientFilesCourse"/>'
        '<pl-code source-file-name="source.py"/>'
        '<pl-graph source-file-name="graph.dot" directory="serverFilesCourse"/>'
        '<pl-file-editor file-name="answer.py" source-file-name="starter.py"/>'
        '<pl-rich-text-editor file-name="essay.html" source-file-name="seed.html"/>'
        '<pl-excalidraw source-file-name="drawing.json" directory="clientFilesQuestion"/>'
        '<pl-xss-safe source-file-name="text.html"/>'
        '<pl-template file-name="question.mustache" directory="question">'
        '<pl-variable name="x" file-name="value.txt" directory="serverFilesCourse"/>'
        "</pl-template>"
        '<pl-prairiedraw-figure script-name="drawing.js"/>'
    )

    references = collect_file_references(html, "question", elements, options)

    assert {(ref.tag, ref.attribute, ref.path) for ref in references} == {
        ("pl_figure", "file-name", question / "clientFilesQuestion/diagram.png"),
        ("pl-file-download", "file-name", tmp_path / "clientFilesCourse/data.csv"),
        ("pl-code", "source-file-name", question / "source.py"),
        ("pl-graph", "source-file-name", tmp_path / "serverFilesCourse/graph.dot"),
        ("pl-file-editor", "source-file-name", question / "starter.py"),
        ("pl-rich-text-editor", "source-file-name", question / "seed.html"),
        (
            "pl-excalidraw",
            "source-file-name",
            question / "clientFilesQuestion/drawing.json",
        ),
        ("pl-xss-safe", "source-file-name", question / "text.html"),
        ("pl-template", "file-name", question / "question.mustache"),
        ("pl-variable", "file-name", tmp_path / "serverFilesCourse/value.txt"),
        ("pl-prairiedraw-figure", "script-name", question / "drawing.js"),
    }


def test_core_child_tags_require_owning_element() -> None:
    elements = {
        "pl-template": _core("pl-template"),
        "pl-multiple-choice": _core("pl-multiple-choice"),
    }
    nodes = lxml.html.fragments_fromstring(
        '<pl-template><pl-variable name="x"/></pl-template>'
        '<pl-multiple-choice><pl-answer correct="true"/></pl-multiple-choice>'
        "<pl-answer/><pl-template><pl-typo/></pl-template>"
    )
    children = [
        node
        for root in nodes
        for node in root.iter()
        if node.tag in {"pl-variable", "pl-answer", "pl-typo"}
    ]
    assert [is_owned_child_tag(child, elements) for child in children] == [
        True,
        True,
        False,
        False,
    ]


def test_rendered_dynamic_urls_decode_names_and_ignore_static_urls() -> None:
    html = (
        '<img src="/generatedFilesQuestion/space%20name.png?x=1">'
        '<a href="/generatedFilesQuestion/submission/2/chart.svg"></a>'
        '<a href="/clientFilesQuestion/other.png"></a>'
        '<a href="http://[your-server]/x"></a>'
        '<a href="//[a"></a>'
        '<a href="http://[your-server]/generatedFilesQuestion/bad.png"></a>'
    )
    assert rendered_dynamic_filenames(html) == {"space name.png", "chart.svg"}


def test_legacy_attribute_aliases_use_hyphenated_precedence(tmp_path: Path) -> None:
    question = tmp_path / "question"
    options = {
        "question_path": str(question),
        "client_files_question_path": str(question / "clientFilesQuestion"),
    }
    elements = {
        "pl_figure": _core("pl-figure"),
        "pl-code": _core("pl-code"),
        "pl-template": _core("pl-template"),
        "pl-prairiedraw-figure": _core("pl-prairiedraw-figure"),
    }
    references = collect_file_references(
        '<pl_figure file_name="diagram.png"/>'
        '<pl-code source_file_name="missing.py"/>'
        '<pl-template file_name="legacy.mustache" directory="question"/>'
        '<pl-prairiedraw-figure script_name="drawing.js"/>'
        '<pl-code source-file-name="preferred.py" source_file_name="ignored.py"/>',
        "question",
        elements,
        options,
    )
    assert [(ref.attribute, ref.filename) for ref in references] == [
        ("file-name", "diagram.png"),
        ("source-file-name", "missing.py"),
        ("file-name", "legacy.mustache"),
        ("script-name", "drawing.js"),
        ("source-file-name", "preferred.py"),
    ]


def test_file_references_obey_panel_visibility(tmp_path: Path) -> None:
    elements = {
        name: _core(name)
        for name in (
            "pl-code",
            "pl-question-panel",
            "pl-answer-panel",
            "pl-submission-panel",
            "pl-hide-in-panel",
        )
    }
    html = (
        '<pl-question-panel><pl-code source-file-name="question.py"/>'
        "</pl-question-panel>"
        '<pl-answer-panel><pl-code source-file-name="answer.py"/></pl-answer-panel>'
        '<pl-submission-panel><pl-code source-file-name="submission.py"/>'
        "</pl-submission-panel>"
        '<pl-hide-in-panel question="true"><pl-code source-file-name="hidden.py"/>'
        "</pl-hide-in-panel>"
    )
    options = {"question_path": str(tmp_path)}
    assert [
        ref.filename
        for ref in collect_file_references(html, "question", elements, options)
    ] == ["question.py"]
    assert [
        ref.filename
        for ref in collect_file_references(html, "answer", elements, options)
    ] == ["answer.py", "hidden.py"]
    assert [
        ref.filename
        for ref in collect_file_references(html, "submission", elements, options)
    ] == ["submission.py", "hidden.py"]


class FileBackend:
    def __init__(self, *, element_file: str = "") -> None:
        self.elements = {
            "pl-figure": _core("pl-figure"),
            "pl_figure": _core("pl-figure"),
            "pl-file-download": _core("pl-file-download"),
            "pl-code": _core("pl-code"),
            "pl-answer-panel": _core("pl-answer-panel"),
            "pl-submission-panel": _core("pl-submission-panel"),
            "pl-hide-in-panel": _core("pl-hide-in-panel"),
        }
        self.phases: list[Phase] = []
        self.element_file = element_file

    def process(
        self, phase: Phase, html: str, data: dict[str, Any]
    ) -> tuple[str | None, set[str]]:
        self.phases.append(phase)
        if phase == "file":
            return self.element_file, set()
        if phase != "render":
            return None, set()
        rendered: list[str] = []
        for root in lxml.html.fragments_fromstring(html):
            if isinstance(root, str):
                continue
            for node in root.iter():
                if node.tag not in {"pl-figure", "pl_figure", "pl-file-download"}:
                    continue
                parent = node.getparent()
                hidden = False
                while parent is not None:
                    if parent.tag in {"pl-answer-panel", "pl-submission-panel"}:
                        hidden = parent.tag != f"pl-{data['panel']}-panel"
                    if parent.tag == "pl-hide-in-panel":
                        hidden = parent.get(data["panel"]) == "true"
                    if hidden:
                        break
                    parent = parent.getparent()
                if hidden:
                    continue
                filename = node.get("file-name") or node.get("file_name") or ""
                url = f"/generatedFilesQuestion/{quote(filename)}"
                rendered.append(
                    f'<img src="{url}">'
                    if node.tag in {"pl-figure", "pl_figure"}
                    else f'<a href="{url}">Download</a>'
                )
        return "".join(rendered), set()

    def unresolved_elements(self, _html: str) -> set[str]:
        return set()


def _harness(
    tmp_path: Path,
    html: str,
    server_source: str,
    backend: FileBackend | None = None,
    *,
    manual: bool = False,
) -> tuple[QuestionHarness, FileBackend]:
    schema = tmp_path / ".prairielearn/schemas/infoQuestion.json"
    schema.parent.mkdir(parents=True)
    schema.write_text("{}", encoding="utf-8")
    question = tmp_path / "questions/example"
    question.mkdir(parents=True)
    (question / "info.json").write_text(
        '{"type":"v3","gradingMethod":"Manual"}' if manual else '{"type":"v3"}',
        encoding="utf-8",
    )
    (question / "question.html").write_text(html, encoding="utf-8")
    (question / "server.py").write_text(server_source, encoding="utf-8")
    selected = backend or FileBackend()
    return (
        QuestionHarness(
            question, cast(PrairieLearnBackend, selected), course_root=tmp_path
        ),
        selected,
    )


def test_static_files_are_checked_per_seed(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl-figure file-name="{{params.name}}"/>',
        "def generate(data):\n"
        "    data['params']['name'] = f\"image-{data['variant_seed']}.png\"\n",
    )
    image = harness.question.directory / "clientFilesQuestion/image-0.png"
    image.parent.mkdir()
    image.write_bytes(b"image")

    harness.run_references(0)
    with pytest.raises(HarnessError, match="image-1.png") as error:
        harness.run_references(1)
    assert "seed 1" in str(error.value)
    assert str(harness.question.directory / "clientFilesQuestion/image-1.png") in str(
        error.value
    )
    assert backend.phases.count("prepare") == 2
    assert "file" not in backend.phases


def test_prepare_hook_can_set_render_time_filenames(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl-code source-file-name="{{params.source}}"/>'
        '<pl-figure type="dynamic" file-name="{{params.plot}}"/>',
        "def prepare(data):\n"
        "    data['params']['source'] = 'source.py'\n"
        "    data['params']['plot'] = 'plot.png'\n"
        "def file(data):\n"
        "    return b'plot data'\n",
    )
    (harness.question.directory / "source.py").write_text("print(1)", encoding="utf-8")

    harness.run_references(3)
    assert backend.phases.count("file") == 1


def test_hidden_and_submission_only_files_do_not_fail_references(
    tmp_path: Path,
) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-answer-panel><pl-code source-file-name="missing.py"/>'
        "</pl-answer-panel>"
        '<pl-submission-panel><pl-figure type="dynamic" '
        'file-name="{{submitted_answers.plot}}"/></pl-submission-panel>'
        '<pl-hide-in-panel question="true" answer="true">'
        '<pl-code source-file-name="also-missing.py"/></pl-hide-in-panel>',
        "",
    )
    harness.question.info_path.write_text(
        '{"type":"v3","showCorrectAnswer":false}', encoding="utf-8"
    )
    harness.run_references(0)


def test_legacy_file_attributes_are_checked_in_harness(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl_figure file_name="diagram.png"/><pl-code source_file_name="missing.py"/>',
        "",
    )
    image = harness.question.directory / "clientFilesQuestion/diagram.png"
    image.parent.mkdir()
    image.write_bytes(b"image")
    with pytest.raises(HarnessError, match="missing.py") as error:
        harness.run_references(0)
    assert "diagram.png" not in str(error.value)


def test_legacy_dynamic_figure_filename_is_requested(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl_figure type="dynamic" file_name="legacy.png"/>',
        "def file(data):\n"
        "    if data['filename'] == 'legacy.png':\n"
        "        return b'image data'\n",
    )
    harness.run_references(0)
    assert backend.phases.count("file") == 1
    assert QuestionHarness._dynamic_filenames(
        '<pl_figure type="dynamic" file_name="legacy.png"/>'
    ) == ("legacy.png",)


def test_dynamic_figure_requires_data_for_each_seed(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl-figure type="dynamic" file-name="{{params.name}}"/>',
        "def generate(data):\n"
        "    data['params']['name'] = f\"image-{data['variant_seed']}.png\"\n"
        "def file(data):\n"
        "    if data['filename'] == 'image-0.png':\n"
        "        return b'image data'\n",
    )

    harness.run_references(0)
    with pytest.raises(FileReferenceError, match="image-1.png") as error:
        harness.run_references(1)
    assert "seed 1" in str(error.value)
    assert "question" in str(error.value)
    assert backend.phases.count("file") == 2


@pytest.mark.parametrize(
    "file_source",
    ["", "def file(data):\n    return None\n", "def file(data):\n    return b''\n"],
)
@pytest.mark.parametrize("tag", ["pl-figure", "pl-file-download"])
def test_dynamic_figure_rejects_missing_or_empty_file_hook(
    tmp_path: Path, file_source: str, tag: str
) -> None:
    harness, _ = _harness(
        tmp_path,
        f'<{tag} type="dynamic" file-name="plot.png"/>',
        file_source,
    )
    with pytest.raises(FileReferenceError, match=r"define file\(data\)"):
        harness.run_references(7)


def test_dynamic_figure_requires_a_filename(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-figure type="dynamic" file-name=""/>',
        "def file(data):\n    return b'image'\n",
    )
    with pytest.raises(HarnessError, match="filename is empty"):
        harness.run_references(0)


def test_manual_question_checks_variant_dynamic_file(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-figure type="dynamic" file-name="plot.png"/>',
        "import io\n"
        "def test(data):\n    raise RuntimeError('grading reached')\n"
        "def file(data):\n    return io.BytesIO(b'image')\n",
        manual=True,
    )
    harness.run_references(4)


def test_dynamic_file_rejects_competing_element_and_server_data(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-figure type="dynamic" file-name="plot.png"/>',
        "def file(data):\n    return b'server image'\n",
        FileBackend(element_file="aW1hZ2U="),
    )
    with pytest.raises(HarnessError, match="overwrite nonempty element file data"):
        harness.run_references(0)


def test_submission_file_uses_graded_submission_data(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl-submission-panel><pl-figure type="dynamic" file-name="submitted.png"/>'
        "</pl-submission-panel>",
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n"
        "    if data['filename'] == 'submitted.png' and "
        "data['submitted_answers'].get('x') == 'good':\n"
        "        return b'submission image'\n",
    )
    harness.run_references(0)
    assert "file" not in backend.phases
    harness.run_grade(0)
    assert backend.phases.count("file") == 1


def test_submission_named_file_waits_for_graded_answers(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl-submission-panel><pl-figure type="dynamic" '
        'file-name="{{submitted_answers.plot}}"/></pl-submission-panel>',
        "def test(data):\n"
        "    data['raw_submitted_answers']['plot'] = 'graded.png'\n"
        "    data['partial_scores']['plot'] = {'score': 1}\n"
        "def file(data):\n"
        "    if data['filename'] == 'graded.png':\n"
        "        return b'plot data'\n",
    )
    harness.run_references(5)
    assert "file" not in backend.phases
    harness.run_grade(5)
    assert backend.phases.count("file") == 1


def test_submission_source_file_is_checked_with_graded_answers(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        "<pl-submission-panel><pl-code "
        'source-file-name="{{submitted_answers.source}}"/></pl-submission-panel>',
        "def test(data):\n"
        "    data['raw_submitted_answers']['source'] = 'graded.py'\n"
        "    data['partial_scores']['source'] = {'score': 1}\n",
    )
    harness.run_references(2)
    with pytest.raises(HarnessError, match="graded.py"):
        harness.run_grade(2)
    (harness.question.directory / "graded.py").write_text("print(1)", encoding="utf-8")
    harness.run_grade(2)


def test_unreferenced_generated_file_warns_in_grade(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-answer-panel><pl-figure type="dynamic" file-name="unused.png"/>'
        "</pl-answer-panel>",
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n"
        "    if data['filename'] == 'unused.png':\n"
        "        return b'unused image'\n",
    )
    harness.question.info_path.write_text(
        '{"type":"v3","showCorrectAnswer":false}', encoding="utf-8"
    )
    harness.run_references(0)
    with pytest.warns(UserWarning, match="unused.png.*not referenced"):
        harness.run_grade(0)


def test_file_hook_output_without_any_reference_warns(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        "<p>Question</p>",
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n"
        "    return b'unused data'\n",
    )
    with pytest.warns(UserWarning, match="no generated file is referenced"):
        harness.run_grade(0)


def test_unreferenced_file_hook_failure_warns(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-answer-panel><pl-figure type="dynamic" file-name="unused.png"/>'
        "</pl-answer-panel>",
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n"
        "    raise RuntimeError('unused file failed')\n",
    )
    harness.question.info_path.write_text(
        '{"type":"v3","showCorrectAnswer":false}', encoding="utf-8"
    )
    with pytest.warns(UserWarning, match="unused.png.*unused file failed"):
        harness.run_grade(0)


def test_malformed_link_does_not_fail_grade_without_dynamic_files(
    tmp_path: Path,
) -> None:
    class MalformedLinkBackend(FileBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            result, processed = super().process(phase, html, data)
            if phase == "render":
                return (result or "") + '<a href="http://[your-server]/x">', processed
            return result, processed

    harness, _ = _harness(
        tmp_path,
        "<p>Question</p>",
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n",
        MalformedLinkBackend(),
    )
    harness.run_grade(0)


def test_submission_file_requires_data_after_grading(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-submission-panel><pl-figure type="dynamic" file-name="submitted.png"/>'
        "</pl-submission-panel>",
        "def test(data):\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n    return None\n",
    )
    harness.run_references(0)
    with pytest.raises(FileReferenceError, match="submission panel.*submitted.png"):
        harness.run_grade(0)


def test_course_element_override_is_not_checked_as_core(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl-figure file-name="missing.png"/>',
        "",
    )
    backend.elements["pl-figure"] = {"type": "course", "name": "pl-figure"}
    harness.run_references(0)
