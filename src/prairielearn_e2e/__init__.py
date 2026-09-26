"""End-to-end contract tests for PrairieLearn question directories."""

from importlib.metadata import version

from .backend import PrairieLearnBackend
from .discovery import QuestionCase, discover_questions
from .harness import LifecycleResult, QuestionHarness
from .parallel import run_parallel

__version__ = version("pl-e2e-test")

__all__ = (
    "LifecycleResult",
    "PrairieLearnBackend",
    "QuestionCase",
    "QuestionHarness",
    "__version__",
    "discover_questions",
    "run_parallel",
)
