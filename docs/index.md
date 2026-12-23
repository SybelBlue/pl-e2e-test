# pl-e2e-test

`pl-e2e-test` fuzzes PrairieLearn v3 question lifecycles using the real Python
element runtime. It provides a command-line runner and a Python API for course
repositories.

**Project status: v0.x.** The command-line interface and Python API may change
before 1.0. Pin the package version in course projects that need a stable setup.

## Start here

- {doc}`getting-started` — install the tool and run your first question tests.
- {doc}`use-in-ci` — run the suite in GitHub Actions, then add sharding and JUnit reports.
- {doc}`api` — use the public Python classes and functions.

The source and issue tracker are on [GitHub](https://github.com/SybelBlue/pl-e2e-test).

```{toctree}
:caption: Start here
:maxdepth: 2

getting-started
use-in-ci
```

```{toctree}
:caption: Guides
:maxdepth: 2

parallel
runtime
configuration
diff
```

```{toctree}
:caption: Reference
:maxdepth: 2

api
```
