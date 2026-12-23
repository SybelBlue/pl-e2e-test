from __future__ import annotations

import json
import warnings
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import lxml.html
import pytest

from prairielearn_e2e import PrairieLearnBackend, QuestionHarness
from prairielearn_e2e.contract import Phase
from prairielearn_e2e.errors import FileReferenceError, HarnessError
from prairielearn_e2e.file_references import (
    generated_filename,
    rendered_generated_filenames,
    rendered_static_files,
)
from prairielearn_e2e.harness import ReferencePrerequisiteError


def _core(name: str) -> dict[str, str]:
    return {"type": "core", "name": name}


def test_rendered_urls_follow_the_selected_runtime(tmp_path: Path) -> None:
    options = {
        "client_files_question_dynamic_url": "/generatedFilesQuestion",
        "client_files_question_url": "/clientFilesQuestion",
        "client_files_question_path": str(tmp_path / "clientFilesQuestion"),
        "client_files_course_url": "/clientFilesCourse",
        "client_files_course_path": str(tmp_path / "clientFilesCourse"),
    }
    expanded = (
        '<img src="/generatedFilesQuestion/literal.png">'
        '<img src="/clientFilesQuestion/literal.png">'
    )
    rendered = (
        expanded
        + '<img src="/generatedFilesQuestion/plot%20one.png">'
        + '<img src="/clientFilesQuestion/diagram.png">'
        + '<a href="/clientFilesCourse/data.csv?download=1">Download</a>'
    )

    assert rendered_generated_filenames(rendered, options) == (
        "literal.png",
        "plot one.png",
    )
    assert {
        (ref.url, ref.path, ref.root)
        for ref in rendered_static_files(rendered, options)
    } == {
        (
            "/clientFilesQuestion/literal.png",
            tmp_path / "clientFilesQuestion/literal.png",
            tmp_path / "clientFilesQuestion",
        ),
        (
            "/clientFilesQuestion/diagram.png",
            tmp_path / "clientFilesQuestion/diagram.png",
            tmp_path / "clientFilesQuestion",
        ),
        (
            "/clientFilesCourse/data.csv?download=1",
            tmp_path / "clientFilesCourse/data.csv",
            tmp_path / "clientFilesCourse",
        ),
    }


def test_rendered_dynamic_urls_decode_names_and_ignore_malformed_urls() -> None:
    html = (
        '<img src="/generatedFilesQuestion/space%20name.png?x=1">'
        '<a href="/generatedFilesQuestion/submission/2/chart.svg"></a>'
        '<a href="/clientFilesQuestion/other.png"></a>'
        '<a href="http://[your-server]/x"></a>'
        '<a href="//[a"></a>'
        '<a href="http://[your-server]/generatedFilesQuestion/bad.png"></a>'
    )
    assert set(
        rendered_generated_filenames(
            html, {"client_files_question_dynamic_url": "/generatedFilesQuestion"}
        )
    ) == {"space name.png", "submission/2/chart.svg"}
    assert (
        generated_filename("/generatedFilesQuestion/", "/generatedFilesQuestion") == ""
    )
    assert (
        generated_filename("/generatedFilesQuestion", "/generatedFilesQuestion") == ""
    )


def test_literal_generated_url_is_checked_each_time_it_is_rendered() -> None:
    options = {"client_files_question_dynamic_url": "/generatedFilesQuestion"}
    expanded = '<img src="/generatedFilesQuestion/literal.png">'
    rendered = expanded + expanded
    assert rendered_generated_filenames(rendered, options) == ("literal.png",) * 2


def test_only_browser_url_attributes_are_checked(tmp_path: Path) -> None:
    html = (
        '<div data-base="/generatedFilesQuestion" '
        'data-static-base="/clientFilesQuestion/" '
        'data-options=\'{"src":"/generatedFilesQuestion/json.png"}\' '
        'style="background-image:url(/generatedFilesQuestion/bg.png)" '
        "data-popover='<img src=\"/generatedFilesQuestion/popover.png\">'></div>"
        '<img srcset="/clientFilesQuestion/a.png 1x, /clientFilesQuestion/b.png 2x">'
        '<img src=" /generatedFilesQuestion/real.png \t">'
        '<object data="/clientFilesQuestion/object.pdf "></object>'
        '<a href="/clientFilesQuestion/">Files</a>'
    )
    options = {
        "client_files_question_dynamic_url": "/generatedFilesQuestion",
        "client_files_question_url": "/clientFilesQuestion",
        "client_files_question_path": str(tmp_path / "clientFilesQuestion"),
        "client_files_course_url": "/clientFilesCourse",
        "client_files_course_path": str(tmp_path / "clientFilesCourse"),
    }
    assert rendered_generated_filenames(html, options) == ("real.png",)
    assert [
        (ref.url, ref.path.name) for ref in rendered_static_files(html, options)
    ] == [("/clientFilesQuestion/object.pdf", "object.pdf")]


def test_external_urls_do_not_resolve_as_generated_files() -> None:
    prefix = "/generatedFilesQuestion"
    assert (
        generated_filename(
            "https://other.example/pl/generatedFilesQuestion/z.png", prefix
        )
        is None
    )
    assert generated_filename("/pl/generatedFilesQuestion/z.png", prefix) is None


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
                if node.tag not in {
                    "pl-figure",
                    "pl_figure",
                    "pl-file-download",
                    "pl-code",
                }:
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
                if node.tag == "pl-code":
                    source_name = (
                        node.get("source-file-name")
                        if "source-file-name" in node.attrib
                        else node.get("source_file_name")
                    )
                    if source_name:
                        source_path = (
                            Path(data["options"]["question_path"]) / source_name
                        )
                        if not source_path.is_file():
                            raise FileNotFoundError(source_path)
                    continue
                filename = node.get("file-name") or node.get("file_name") or ""
                directory = node.get("directory", "clientFilesQuestion")
                prefix = (
                    "/generatedFilesQuestion"
                    if node.get("type") == "dynamic"
                    else f"/{directory}"
                )
                url = f"{prefix}/{quote(filename)}"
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


def _harness_with_core_controller(
    tmp_path: Path, html: str, name: str, controller: str
) -> QuestionHarness:
    question_harness, _ = _harness(tmp_path, html, "")
    elements = tmp_path / "core-elements"
    element = elements / name
    element.mkdir(parents=True)
    (element / "info.json").write_text(
        '{"controller":"controller.py"}', encoding="utf-8"
    )
    (element / "controller.py").write_text(controller, encoding="utf-8")
    backend = PrairieLearnBackend(
        course_root=tmp_path, core_elements_path=elements, commit="test"
    )
    return QuestionHarness(
        question_harness.question.directory, backend, course_root=tmp_path
    )


def test_child_tag_follows_selected_controller(tmp_path: Path) -> None:
    markup = "<pl-multiple-choice><pl-answer>choice</pl-answer></pl-multiple-choice>"
    newer = _harness_with_core_controller(
        tmp_path / "newer",
        markup,
        "pl-multiple-choice",
        "def render(element_html, data):\n    return '<span>choice</span>'\n",
    )
    newer.run_references(0)
    older = _harness_with_core_controller(
        tmp_path / "older",
        markup,
        "pl-multiple-choice",
        "def render(element_html, data):\n    return '<pl-answer>choice</pl-answer>'\n",
    )
    with pytest.raises(HarnessError, match="<pl-answer>"):
        older.run_references(0)


def test_new_core_generated_url_requires_file_data(tmp_path: Path) -> None:
    harness = _harness_with_core_controller(
        tmp_path,
        "<pl-new-output/>",
        "pl-new-output",
        "def render(element_html, data):\n"
        "    return '<img src=\"/generatedFilesQuestion/new.png\">'\n",
    )
    with pytest.raises(FileReferenceError, match="new.png"):
        harness.run_references(3)


def test_selected_controller_owns_changed_static_attribute(tmp_path: Path) -> None:
    markup = '<pl-versioned asset="asset.txt"/>'
    older = _harness_with_core_controller(
        tmp_path / "older",
        markup,
        "pl-versioned",
        "def render(element_html, data):\n    return '<span>versioned</span>'\n",
    )
    older.run_references(1)
    newer = _harness_with_core_controller(
        tmp_path / "newer",
        markup,
        "pl-versioned",
        "from pathlib import Path\n"
        "import lxml.html\n"
        "def render(element_html, data):\n"
        "    node = lxml.html.fragment_fromstring(element_html)\n"
        "    path = Path(data['options']['server_files_course_path']) / node.get('asset')\n"
        "    path.read_text()\n"
        "    return '<span>versioned</span>'\n",
    )
    with pytest.raises(ReferencePrerequisiteError, match="asset.txt"):
        newer.run_references(1)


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
    with pytest.raises(ReferencePrerequisiteError, match="missing.py") as error:
        harness.run_references(0)
    assert isinstance(error.value.cause, FileNotFoundError)
    assert "question panel render" in " ".join(error.value.cause.__notes__)


def test_runtime_source_failure_reports_seed_and_panel(tmp_path: Path) -> None:
    class SourceBackend(FileBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            if phase == "render":
                raise ValueError("Unknown file path")
            return super().process(phase, html, data)

    harness, backend = _harness(
        tmp_path,
        '<pl-code source-file-name="missing.py"/>',
        "",
        SourceBackend(),
    )
    with pytest.raises(ReferencePrerequisiteError, match="Unknown file path") as error:
        harness.run_references(2)
    assert "seed 2" in " ".join(error.value.cause.__notes__)
    assert "question panel render" in " ".join(error.value.cause.__notes__)
    assert backend.phases == ["prepare"]


def test_dynamic_file_inside_template_is_checked(tmp_path: Path) -> None:
    class TemplateBackend(FileBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            if phase == "render":
                return '<img src="/generatedFilesQuestion/plot.png">', set()
            return super().process(phase, html, data)

    backend = TemplateBackend()
    backend.elements["pl-template"] = _core("pl-template")
    harness, _ = _harness(
        tmp_path,
        '<pl-template file-name="plot.html" directory="question"/>',
        "",
        backend,
    )
    (harness.question.directory / "plot.html").write_text(
        '<pl-figure type="dynamic" file-name="plot.png"/>', encoding="utf-8"
    )
    with pytest.raises(FileReferenceError, match="plot.png"):
        harness.run_references(0)


def test_template_generated_file_does_not_trigger_sentinel_warning(
    tmp_path: Path,
) -> None:
    class TemplateBackend(FileBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            if phase == "render":
                return '<img src="/generatedFilesQuestion/plot.png">', set()
            return super().process(phase, html, data)

    backend = TemplateBackend()
    backend.elements["pl-template"] = _core("pl-template")
    harness, _ = _harness(
        tmp_path,
        '<pl-template file-name="plot.html" directory="question"/>',
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n    return b'plot data'\n",
        backend,
    )
    (harness.question.directory / "plot.html").write_text(
        '<pl-figure type="dynamic" file-name="plot.png"/>', encoding="utf-8"
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        harness.run_grade(0)


def test_submission_dynamic_file_inside_template_is_checked(tmp_path: Path) -> None:
    class TemplateBackend(FileBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            if phase == "render":
                if data["panel"] == "submission":
                    return (
                        '<img src="/generatedFilesQuestion/submission/plot.png">',
                        set(),
                    )
                return "", set()
            return super().process(phase, html, data)

    backend = TemplateBackend()
    backend.elements["pl-template"] = _core("pl-template")
    harness, _ = _harness(
        tmp_path,
        '<pl-submission-panel><pl-template file-name="plot.html" '
        'directory="question"/></pl-submission-panel>',
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n",
        backend,
    )
    (harness.question.directory / "plot.html").write_text(
        '<pl-figure type="dynamic" file-name="submission/plot.png"/>',
        encoding="utf-8",
    )
    harness.run_references(0)
    with pytest.raises(FileReferenceError, match="submission/plot.png"):
        harness.run_grade(0)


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


def test_hidden_literal_cannot_cancel_rendered_dynamic_file(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-answer-panel><img src="/generatedFilesQuestion/plot.png">'
        '</pl-answer-panel><pl-figure type="dynamic" file-name="plot.png"/>',
        "",
    )
    with pytest.raises(FileReferenceError, match="plot.png"):
        harness.run_references(0)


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
    with pytest.raises(HarnessError, match="empty filename"):
        harness.run_references(0)


def test_dynamic_filename_keeps_variant_prefix(tmp_path: Path) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-figure type="dynamic" file-name="variant/plot.png"/>',
        "",
    )
    with pytest.raises(FileReferenceError, match="variant/plot.png"):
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
    with pytest.raises(FileNotFoundError, match="graded.py"):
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


def test_literal_generated_url_requires_file_data_and_hook_errors_fail(
    tmp_path: Path,
) -> None:
    class UrlBackend(FileBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            if phase == "render":
                return html, set()
            return super().process(phase, html, data)

    harness, _ = _harness(
        tmp_path,
        '<img src="{{options.client_files_question_dynamic_url}}/my%20plot.png">',
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n"
        "    raise RuntimeError('file hook failed')\n",
        UrlBackend(),
    )
    with pytest.raises(RuntimeError, match="file hook failed"):
        harness.run_references(0)
    with pytest.raises(RuntimeError, match="file hook failed"):
        harness.run_grade(0)


@pytest.mark.parametrize(
    "html",
    [
        "<p>Question</p>",
        (
            '<pl-answer-panel><pl-figure type="dynamic" '
            'file-name="unused.png"/></pl-answer-panel>'
        ),
    ],
)
@pytest.mark.parametrize(
    ("file_hook", "message"),
    [
        ("print('surprise')", "unexpected console output"),
        ("return {'bad': 'data'}", "unsupported value"),
        ("data['params']['changed'] = True", "illegally modified"),
    ],
)
def test_unreferenced_file_probe_preserves_harness_errors(
    tmp_path: Path, html: str, file_hook: str, message: str
) -> None:
    harness, _ = _harness(
        tmp_path,
        html,
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        f"def file(data):\n    {file_hook}\n",
    )
    harness.question.info_path.write_text(
        '{"type":"v3","showCorrectAnswer":false}', encoding="utf-8"
    )
    with pytest.raises(HarnessError, match=message):
        harness.run_grade(0)


@pytest.mark.parametrize("filename", ["../server.py", "//etc/hosts"])
def test_static_file_cannot_escape_client_directory(
    tmp_path: Path, filename: str
) -> None:
    harness, _ = _harness(tmp_path, f'<pl-figure file-name="{filename}"/>', "")
    with pytest.raises(HarnessError, match="missing rendered static files"):
        harness.run_references(0)


def test_skipping_references_also_skips_submission_reference_checks(
    tmp_path: Path,
) -> None:
    class SubmissionBackend(FileBackend):
        def process(
            self, phase: Phase, html: str, data: dict[str, Any]
        ) -> tuple[str | None, set[str]]:
            if phase == "render":
                return (
                    (
                        '<x-widget><img src="/clientFilesQuestion/missing.png">'
                        '<img src="/generatedFilesQuestion/missing.png"></x-widget>'
                    ),
                    set(),
                )
            return super().process(phase, html, data)

    harness, _ = _harness(
        tmp_path,
        "<p>Question</p>",
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n",
        SubmissionBackend(),
    )
    (harness.question.directory / ".question-e2e.json").write_text(
        json.dumps({"skip_methods": {"references": "browser only"}}),
        encoding="utf-8",
    )
    harness.run_grade(0)


def test_skipping_references_does_not_warn_for_rendered_dynamic_file(
    tmp_path: Path,
) -> None:
    harness, _ = _harness(
        tmp_path,
        '<pl-figure type="dynamic" file-name="plot.png"/>',
        "def test(data):\n"
        "    data['raw_submitted_answers']['x'] = 'good'\n"
        "    data['partial_scores']['x'] = {'score': 1}\n"
        "def file(data):\n    return b'plot data'\n",
    )
    (harness.question.directory / ".question-e2e.json").write_text(
        json.dumps({"skip_methods": {"references": "browser only"}}),
        encoding="utf-8",
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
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


def test_course_element_rendered_static_url_is_checked(tmp_path: Path) -> None:
    harness, backend = _harness(
        tmp_path,
        '<pl-figure file-name="missing.png"/>',
        "",
    )
    backend.elements["pl-figure"] = {"type": "course", "name": "pl-figure"}
    with pytest.raises(HarnessError, match="missing.png"):
        harness.run_references(0)
