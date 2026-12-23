"""Entry point for ``python -m prairielearn_e2e.watch``."""

from __future__ import annotations

import sys

from ..cli import main

raise SystemExit(main(["watch", *sys.argv[1:]]))
