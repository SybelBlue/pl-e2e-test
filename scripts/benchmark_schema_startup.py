"""Compare course, cached, and first-use question-schema startup paths.

Run with ``uv run --no-sync python scripts/benchmark_schema_startup.py``.
The fixture uses a pinned local Git repository and an already-active runtime so the
measurement isolates schema resolution from network and uv environment setup.
"""

from __future__ import annotations

import argparse
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from pl_e2e_test.repository import PrairieLearnRepository, PrairieLearnSource


def _git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _course(root: Path, *, with_schema: bool) -> None:
    question = root / "questions" / "example"
    question.mkdir(parents=True)
    (question / "info.json").write_text('{"type":"v3"}', encoding="utf-8")
    (question / "question.html").write_text("<p>Hello</p>", encoding="utf-8")
    if with_schema:
        schema = root / ".prairielearn/schemas/infoQuestion.json"
        schema.parent.mkdir(parents=True)
        schema.write_text("{}", encoding="utf-8")


def _run(course: Path, cache_root: Path, environment: dict[str, str]) -> float:
    # Patch the cache root inside the process without touching the user's cache.
    program = (
        "from pathlib import Path; "
        "from pl_e2e_test import cli, repository; "
        f"repository._default_cache_root = lambda: Path({str(cache_root)!r}); "
        "raise SystemExit(cli.main())"
    )
    command = [
        sys.executable,
        "-c",
        program,
        "run",
        "--course-root",
        str(course),
        "--question-path",
        "questions/example",
        "--seed-count",
        "1",
        "--",
        "-m",
        "generate",
    ]
    start = time.perf_counter()
    result = subprocess.run(
        command, capture_output=True, text=True, env=environment, check=False
    )
    elapsed = time.perf_counter() - start
    if result.returncode != 0:
        raise RuntimeError(
            f"Benchmark command failed ({result.returncode}):\n{result.stderr}"
        )
    return elapsed


def _summary(samples: list[float]) -> str:
    ordered = sorted(samples)
    p95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
    return f"median={statistics.median(samples):.3f}s p95={p95:.3f}s"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=20)
    args = parser.parse_args()
    if args.iterations < 2:
        parser.error("--iterations must be at least 2")

    with tempfile.TemporaryDirectory(prefix="pl-e2e-schema-bench-") as directory:
        root = Path(directory)
        source_repository = root / "prairielearn-source"
        source_repository.mkdir()
        _git(source_repository, "init", "--quiet")
        _git(source_repository, "config", "user.name", "Schema benchmark")
        _git(source_repository, "config", "user.email", "benchmark@example.invalid")
        source_schema = (
            source_repository
            / "apps/prairielearn/src/schemas/schemas/infoQuestion.json"
        )
        source_schema.parent.mkdir(parents=True)
        source_schema.write_text("{}", encoding="utf-8")
        _git(source_repository, "add", ".")
        _git(source_repository, "commit", "--quiet", "-m", "Add schema")
        commit = _git(source_repository, "rev-parse", "HEAD")

        cache_root = root / "cache"
        source = PrairieLearnSource(source_repository.as_uri(), commit)
        selected = PrairieLearnRepository(source, cache_root=cache_root)
        runtime_root = selected.runtime_path
        (runtime_root / "python").mkdir(parents=True)
        (runtime_root / "python/pyproject.toml").write_text("[project]\n")
        (runtime_root / "elements").mkdir()

        with_schema = root / "course-with-schema"
        without_schema = root / "course-without-schema"
        _course(with_schema, with_schema=True)
        _course(without_schema, with_schema=False)
        environment = {
            **os.environ,
            "PL_E2E_RUNTIME_ROOT": str(runtime_root),
            "PL_E2E_RUNTIME_URL": source.url,
            "PL_E2E_RUNTIME_SELECTOR": "latest",
            "PL_E2E_RUNTIME_COMMIT": commit,
            "PL_E2E_RUNTIME_SOURCE_PATH": str(source_repository),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }

        # Prime imports and the fallback cache before alternating warm samples.
        _run(with_schema, cache_root, environment)
        _run(without_schema, cache_root, environment)
        course_times: list[float] = []
        cached_times: list[float] = []
        cold_times: list[float] = []
        schema_path = runtime_root / "src/schemas/schemas/infoQuestion.json"
        for iteration in range(args.iterations):
            cases = (
                ("course", course_times),
                ("cached", cached_times),
                ("cold", cold_times),
            )
            for case, samples in cases[iteration % 3 :] + cases[: iteration % 3]:
                if case == "cold":
                    schema_path.unlink()
                course = with_schema if case == "course" else without_schema
                samples.append(_run(course, cache_root, environment))

    baseline = statistics.median(course_times)
    # Adjacent pairs cancel much of the startup noise from imports and scheduling.
    warm_overhead = statistics.median(
        cached - course
        for cached, course in zip(cached_times, course_times, strict=True)
    )
    cold_overhead = statistics.median(
        cold - course for cold, course in zip(cold_times, course_times, strict=True)
    )
    warm_limit = max(0.100, baseline * 0.05)
    print(f"Course schema:   {_summary(course_times)}")
    print(f"Cached fallback: {_summary(cached_times)}")
    print(f"Cold fallback:   {_summary(cold_times)}")
    print(f"Warm overhead: {warm_overhead:+.3f}s (limit {warm_limit:.3f}s)")
    print(f"Cold local overhead: {cold_overhead:+.3f}s (limit 0.250s)")
    return int(warm_overhead > warm_limit or cold_overhead > 0.250)


if __name__ == "__main__":
    raise SystemExit(main())
