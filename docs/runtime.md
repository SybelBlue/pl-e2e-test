# PrairieLearn runtime

The harness validates question metadata against the course's
`.prairielearn/schemas/infoQuestion.json` when present. If it is missing, the harness
uses `infoQuestion.json` from the selected PrairieLearn revision and caches that one
file by revision. The first fallback use may need network access to retrieve the schema
blob; later runs use the cached file. An existing but invalid course schema is reported
as an error rather than silently replaced.

The harness resolves the configured PrairieLearn version before each run. The default,
`latest`, resolves the Git source's remote `HEAD`; a full
commit, branch, or unambiguous tag can be selected instead. Moving selectors require
network access and never silently fall back to stale cache state.

The selected revision's Python package and core elements are always used together. The
harness keeps a blob-filtered bare repository in the platform-standard user cache and
hydrates `apps/prairielearn/python` and `apps/prairielearn/elements`. The schema is
retrieved separately only when the course does not provide one. The harness launches
the selected Python package through a frozen uv overlay, without changing the course's
`pyproject.toml`, `uv.lock`, or virtual environment. A previously hydrated exact commit
can be reused offline when its uv dependencies and any needed fallback schema are also
cached.

To use an existing PrairieLearn worktree or bare repository instead, pass
`--prairielearn-path /path/to/PrairieLearn`. The repository must already contain the
selected revision. An explicit path is authoritative: the harness resolves selectors
against its local refs, does not fetch into it, and does not fall back to the managed
cache. For a local repository, `latest` means its current `HEAD`.

Inspect available revisions without contacting remotes:

```sh
uv run pl-e2e-test instances
```

Add `--refresh` to resolve the configured moving selector and verify remote access.
The table distinguishes fully hydrated runtime revisions from legacy element-only cache
entries. Standard cache environment settings such as `XDG_CACHE_HOME` can relocate the
managed cache; CI systems can persist that directory between runs if desired.
Cache use refreshes each repository or hydrated runtime's last-use timestamp. Whenever
the managed cache is used, unlocked items that have been idle for more than 30 days are
removed automatically across all configured PrairieLearn sources.

Read the effective configured selector without resolving it or contacting the network:

```sh
uv run pl-e2e-test version
```

Set `tool.pl-e2e-test.prairielearnVersion` in an existing `pyproject.toml` to a full
commit or verified PrairieLearn release tag with:

```sh
uv run pl-e2e-test version 3.2.0
```

Release tags are verified against the configured PrairieLearn Git source before the
file is changed. Use `--config PATH` to update another existing TOML file. Comments and
unrelated formatting are preserved, and a missing file is not created.

Remove all managed bare repositories and hydrated runtime revisions with:

```sh
uv run pl-e2e-test cache clean
```

The next test run fetches and hydrates its selected PrairieLearn revision again.
