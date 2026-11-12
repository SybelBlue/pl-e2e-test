"""End-to-end contract tests for PrairieLearn question directories."""

from importlib import import_module
from importlib.metadata import version
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .backend import PrairieLearnBackend
    from .config import HarnessConfig, load_config
    from .discovery import QuestionCase, discover_questions
    from .harness import LifecycleResult, QuestionHarness
    from .parallel import run_parallel

__version__ = version("pl-e2e-test")

__all__ = (
    "HarnessConfig",
    "LifecycleResult",
    "PrairieLearnBackend",
    "QuestionCase",
    "QuestionHarness",
    "__version__",
    "discover_questions",
    "load_config",
    "run_parallel",
)


_LAZY_EXPORTS = {
    "HarnessConfig": (".config", "HarnessConfig"),
    "LifecycleResult": (".harness", "LifecycleResult"),
    "PrairieLearnBackend": (".backend", "PrairieLearnBackend"),
    "QuestionCase": (".discovery", "QuestionCase"),
    "QuestionHarness": (".harness", "QuestionHarness"),
    "discover_questions": (".discovery", "discover_questions"),
    "load_config": (".config", "load_config"),
    "run_parallel": (".parallel", "run_parallel"),
}


def __getattr__(name: str) -> Any:
    """Load PrairieLearn-dependent public objects only after runtime bootstrap."""

    try:
        module_name, attribute = _LAZY_EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(name) from exc
    value = getattr(import_module(module_name, __name__), attribute)
    globals()[name] = value
    return value
