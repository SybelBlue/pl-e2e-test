# Python API

The API is available from `pl_e2e_test`. Python callers upgrading from earlier
releases should change imports from `prairielearn_e2e` to `pl_e2e_test`:

```python
from pl_e2e_test import PrairieLearnBackend, QuestionCase, QuestionHarness
```

`QuestionHarness.run_generate`, `run_prepare`, `run_render`, and `run_grade` execute
increasingly complete portions of the lifecycle. `run_variant` remains an alias for
the complete grade path.

Pass `config=load_config(course_root=course_root)` to `QuestionHarness` to load the
course's TOML settings, or `config=load_config("settings.toml")` for an explicit file.
`load_config` and `HarnessConfig` are exported from `pl_e2e_test`. Omitting
`config` uses the built-in defaults.

The command-line runner and high-level `run_parallel` API perform version resolution
and uv bootstrapping. Manually constructed `PrairieLearnBackend` and `QuestionHarness`
objects continue to use the PrairieLearn package already loaded by their interpreter.

## Reference

The following classes and functions are also exported from `pl_e2e_test`.

```{eval-rst}
.. autosummary::
   :toctree: _autosummary

   pl_e2e_test.backend.PrairieLearnBackend
   pl_e2e_test.config.HarnessConfig
   pl_e2e_test.config.load_config
   pl_e2e_test.discovery.QuestionCase
   pl_e2e_test.discovery.discover_questions
   pl_e2e_test.harness.LifecycleResult
   pl_e2e_test.harness.QuestionHarness
   pl_e2e_test.parallel.run_parallel
```
