"""Sphinx configuration for the pl-e2e-test documentation."""

import os
import tomllib
from pathlib import Path

project = "pl-e2e-test"
author = "pl-e2e-test contributors"
with (Path(__file__).resolve().parents[1] / "pyproject.toml").open(
    "rb"
) as project_file:
    release = tomllib.load(project_file)["project"]["version"]
version = release

extensions = [
    "myst_parser",
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
]

exclude_patterns = ["_build"]
myst_heading_anchors = 4
autosummary_generate = True
autodoc_typehints = "description"
napoleon_google_docstring = True
napoleon_numpy_docstring = True

html_theme = "furo"
html_title = f"pl-e2e-test v{release}"
html_theme_options = {
    "source_repository": "https://github.com/SybelBlue/pl-e2e-test/",
    "source_branch": os.environ.get("READTHEDOCS_GIT_IDENTIFIER", "main"),
    "source_directory": "docs/",
}
