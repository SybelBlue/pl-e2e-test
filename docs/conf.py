"""Sphinx configuration for the pl-e2e-test documentation."""

project = "pl-e2e-test"
author = "pl-e2e-test contributors"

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
html_title = "pl-e2e-test"
html_theme_options = {
    "source_repository": "https://github.com/SybelBlue/pl-e2e-test/",
    "source_branch": "main",
    "source_directory": "docs/",
}
