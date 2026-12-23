# Diff-based fuzzing

The diff runner tests changed question directories. A non-ignored changed file outside
`questions/` selects every question:

```sh
uv run pl-e2e-test diff \
  --base origin/main \
  --head HEAD \
  --seed-count 10
```

Configure optional repository-relative ignore rules in the course's `pyproject.toml`:

```toml
[tool.pl-e2e-test]
diffignore = [
  ".github",
  "README.md",
  "*lock.yaml",
]
```

Rules use Git's native ignore syntax and are evaluated in order, so later rules may
negate earlier ones with `!`. A missing `pyproject.toml`, tool table, or `diffignore`
entry means that no paths are ignored. Additional pytest arguments must follow `--`.

To migrate from `.question-e2e.diffignore`, copy its non-comment rules into the
`diffignore` array. The former file and `--e2ediffignore` option are no longer used.

In pull-request CI, fetch the base commit before running the command and pass the
appropriate base and head SHAs. Set `--fuzz-seed` to replay a reported run.
`pl-e2e-test diff` accepts the same `--shard` and `--shard-report` options. If a diff
selects no questions, it writes a successful empty shard report so the merge job can
still verify that every matrix job completed.
