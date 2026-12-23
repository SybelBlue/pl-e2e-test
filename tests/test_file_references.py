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
    )
    assert rendered_dynamic_filenames(html) == {"space name.png", "chart.svg"}


class FileBackend:
    def __init__(self, *, element_file: str = "") -> None:
        self.elements = {
            "pl-figure": _core("pl-figure"),
            "pl-file-download": _core("pl-file-download"),
            "pl-submission-panel": _core("pl-submission-panel"),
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
                if node.tag not in {"pl-figure", "pl-file-download"}:
                    continue
                parent = node.getparent()
                if (
                    parent is not None
                    and parent.tag == "pl-submission-panel"
                    and data["panel"] != "submission"
                ):
                    continue
                url = f"/generatedFilesQuestion/{quote(node.get('file-name'))}"
                rendered.append(
                    f'<img src="{url}">'
                    if node.tag == "pl-figure"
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
    assert backend.phases == ["prepare", "prepare"]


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
