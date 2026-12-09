# Tooling: type checkers

This note records why hagent uses two type checkers, and where each one
runs (TASK-212).

## The two checkers

- **mypy** is the reference type checker. It runs in strict mode with the
  Pydantic plugin. `mise run typecheck` runs it, and `mise run check` runs
  that task. It checks `app/src`, `app/tests` and `client/src`.
- **ty** is a fast type checker from Astral. The pre-commit hook runs it
  (`uvx ty@1.3.0 check --error-on-warning`). `[tool.ty]` in
  `pyproject.toml` sets its scope: `app/src` and `client/src`.

Both checkers run through `scripts/heavy` with the lock class `typecheck`.
The lock class lets one type check run at a time on the host.

## Measurements

Measured on 2026-12-09, on the same host. ty is version 1.3.0.

| Check | Files | Time | Peak memory |
| --- | --- | --- | --- |
| mypy strict, cold (empty cache) | 647 | 68.5 s | 1.41 GB |
| mypy strict, warm (incremental cache) | 647 | 2.5 s | 0.21 GB |
| ty, no cache | `app/src`, `client/src` | 1.0 s to 2.9 s | 0.37 GB |

The cold mypy run used the `typecheck` lock at the lowest CPU priority.
An earlier measurement on a new worktree gave 35 s and 1.08 GB. A new
worktree has no mypy cache, so its first commit pays the cold time.

ty does not check `app/tests` yet. On 2026-12-09 it reported 354
diagnostics there. A follow-up task triages them.

## Reason for the split

- Each builder commits often, frequently from a new worktree. A cold mypy
  run in the hook costs 35 s to 70 s and more than 1 GB per commit. ty
  costs about 2 s and 0.4 GB, with or without a cache.
- ty does not yet replace mypy. It has no Pydantic plugin, and it does not
  check all the strict flags of the mypy configuration. Thus strict mypy
  stays in `mise run check`, which runs once for each merge.
- Decide later whether mypy can go. The condition: ty covers what the mypy
  configuration checks.

## Suppressions

ty does not obey a `# type: ignore[code]` comment that has a mypy code.
A line that both checkers report thus has two comments:
`# type: ignore[<mypy code>]  # ty: ignore[<ty rule>]`. A comment line
above it, which starts with `# ty:`, gives the reason.

`[tool.ty.rules]` turns off the rule `deprecated`. A follow-up task moves
the code off the deprecated APIs, then turns the rule on again.

## Update ty

1. Change the version in `.pre-commit-config.yaml`.
2. Run `uvx ty@<version> check --error-on-warning`.
3. Fix or suppress each new diagnostic, with a reason.
4. Update the version in this note.
