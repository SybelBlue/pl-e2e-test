from __future__ import annotations

import pytest

from prairielearn_e2e._options import scan_options


def test_scan_options_supports_inline_values_and_stops_at_boundary() -> None:
    assert scan_options(
        ["--base=origin/main", "--head", "feature", "--", "--base", "ignored"],
        {"--base", "--head"},
    ) == {"--base": "origin/main", "--head": "feature"}


def test_scan_options_reports_missing_values() -> None:
    with pytest.raises(ValueError, match="argument --base: expected one argument"):
        scan_options(["--base", "--"], {"--base"})
