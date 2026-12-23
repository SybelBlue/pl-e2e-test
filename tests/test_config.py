from pathlib import Path
from typing import cast

import pytest

from prairielearn_e2e import load_config, pytest_plugin
from prairielearn_e2e.config import DEFAULT_CONFIG, set_prairielearn_version
from prairielearn_e2e.errors import HarnessError
from prairielearn_e2e.html_checks import (
    non_gradable_answer_names,
    validate_declared_answers,
)

from .test_pytest_plugin import FakeConfig


def test_missing_course_config_uses_defaults(tmp_path: Path) -> None:
    assert load_config(course_root=tmp_path) == DEFAULT_CONFIG
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "missing.toml")


def test_custom_selectors_replace_lists_without_changing_defaults(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        "[tool.pl-e2e-test]\n"
        'prairielearnVersion = "release"\n'
        'elementSolutionSelectors = ["custom-input"]\n'
        'nonGradableSelectors = ["custom-display"]\n'
    )
    config = load_config(course_root=tmp_path)
    assert config.prairielearn_version == "release"
    html = '<custom-input answers-name="x"></custom-input><custom-display answers-name="y"></custom-display>'
    assert validate_declared_answers(html, {}, True, config) == ("x", "y")
    assert non_gradable_answer_names(html, config) == {"y"}
    with pytest.raises(HarnessError, match="non-null correct answers"):
        validate_declared_answers(html, {}, True)
    with pytest.raises(HarnessError, match="non-null correct answers"):
        validate_declared_answers('<pl-sketch answers-name="x"/>', {}, True, config)


def test_omitted_settings_keep_defaults_and_empty_lists_disable(tmp_path: Path) -> None:
    path = tmp_path / "settings.toml"
    path.write_text("[tool.pl-e2e-test]\nnonGradableSelectors = []\n")
    config = load_config(path)
    assert config.element_solution_answer_selectors == ("pl-sketch",)
    assert config.non_gradable_answer_selectors == ()
    path.write_text('[project]\nname = "course"\n')
    assert load_config(path) == DEFAULT_CONFIG


def test_course_allowed_unregistered_elements_require_exact_tags_and_reasons(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        "[tool.pl-e2e-test.allowedUnregisteredElements]\n"
        '"x-view" = " Browser component "\n',
        encoding="utf-8",
    )
    assert load_config(path).allowed_unregistered_elements == {
        "x-view": "Browser component"
    }

    for value in ('"X-view" = "reason"', '"x-*" = "reason"', '"x-view" = " "'):
        path.write_text(
            f"[tool.pl-e2e-test.allowedUnregisteredElements]\n{value}\n",
            encoding="utf-8",
        )
        with pytest.raises(TypeError, match="allowedUnregisteredElements"):
            load_config(path)


def test_set_prairielearn_version_preserves_existing_toml(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        "# Course configuration\n"
        "[project]\n"
        'name = "example"\n\n'
        "[tool.pl-e2e-test]\n"
        'prairielearnVersion = "2.0.0" # keep this comment\n'
        'nonGradableSelectors = ["custom-display"]\n',
        encoding="utf-8",
    )

    assert set_prairielearn_version("3.2.0", course_root=tmp_path) == path

    contents = path.read_text(encoding="utf-8")
    assert "# Course configuration" in contents
    assert 'prairielearnVersion = "3.2.0" # keep this comment' in contents
    assert 'nonGradableSelectors = ["custom-display"]' in contents
    assert load_config(path).prairielearn_version == "3.2.0"


def test_set_prairielearn_version_adds_the_missing_tables(tmp_path: Path) -> None:
    path = tmp_path / "settings.toml"
    path.write_text('[project]\nname = "example"\n', encoding="utf-8")

    assert set_prairielearn_version("a" * 40, path) == path

    assert load_config(path).prairielearn_version == "a" * 40
    assert "[tool.pl-e2e-test]" in path.read_text(encoding="utf-8")


def test_set_prairielearn_version_requires_an_existing_toml(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"

    with pytest.raises(FileNotFoundError):
        set_prairielearn_version("a" * 40, course_root=tmp_path)

    assert not path.exists()


@pytest.mark.parametrize(
    "contents",
    [
        "invalid toml",
        'tool = "bad"',
        '[tool]\npl-e2e-test = "bad"',
        '[tool.pl-e2e-test]\nelementSolutionSelectors = "pl-sketch"',
        "[tool.pl-e2e-test]\nnonGradableSelectors = [1]",
        '[tool.pl-e2e-test]\nnonGradableSelectors = [" "]',
        "[tool.pl-e2e-test]\nprairielearnVersion = 1",
        '[tool.pl-e2e-test]\nprairielearnVersion = " "',
        '[tool.pl-e2e-test]\nallowedUnregisteredElements = ["x-view"]',
    ],
)
def test_invalid_config_is_a_usage_error(tmp_path: Path, contents: str) -> None:
    path = tmp_path / "settings.toml"
    path.write_text(contents)
    config = FakeConfig(None)
    config.options["e2e_config"] = str(path)
    with pytest.raises(pytest.UsageError, match="unable to load harness config"):
        pytest_plugin.pytest_configure(cast(pytest.Config, config))


def test_plugin_loads_course_config_and_explicit_override(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pl-e2e-test]\nnonGradableSelectors = []\n"
    )
    config = FakeConfig(None)
    config.options["course_root"] = str(tmp_path)
    pytest_plugin.pytest_configure(cast(pytest.Config, config))
    assert config.stash[pytest_plugin._CONFIG_KEY] == load_config(course_root=tmp_path)

    explicit = tmp_path / "custom settings.toml"
    explicit.write_text("[tool.pl-e2e-test]\nelementSolutionSelectors = []\n")
    config.options["e2e_config"] = str(explicit)
    pytest_plugin.pytest_configure(cast(pytest.Config, config))
    assert config.stash[pytest_plugin._CONFIG_KEY] == load_config(explicit)
    header = pytest_plugin.pytest_report_header(cast(pytest.Config, config))
    assert header is not None
    assert f"--config '{explicit}'" in header
