# Tooling: type checkers and test times

This note records why hagent uses two type checkers, and where each one
runs (TASK-212). It also records the time of the app tests and how to find
a slow test (TASK-236).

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

## The time of the app tests

Measured on 2026-12-11 on the development host: a virtual machine with 6
CPUs, with the temporary files on the disk. Each time is for the whole
suite of about 6,480 tests.

| State | 4 workers | 6 workers |
| --- | --- | --- |
| Before TASK-236 | 793 s to 831 s | not measured |
| No disk sync in the tests | 297 s | 207 s to 238 s |
| Less work in the app and the tests | 204 s | 150 s to 177 s |

The last row used 690 to 825 s of CPU time. One run with 6 workers left at
least 4.9 GB of memory free or in caches. The temporary files of a run used
at most 153 MB.

The suite now waits for the CPU, not for the disk. The speed of the CPU
changes with the load of the physical host: the same loop took 3.8 s and
6.5 s in one hour. Two times are comparable only when one run follows the
other. Compare a change with its base in this way.

## How to find a slow test

1. Run the suite with a report:
   `scripts/heavy uv run pytest -n 4 --dist worksteal --durations=40 --junitxml=<file>`.
   `--durations` lists the slowest steps. The report has the time of each
   test, so you can also add the times for each file.
2. Run the slow test alone with `--durations=0`. The output splits the time
   into setup, call and teardown. A test that is fast alone waited for the
   CPU in the full run.
3. Find what the time is. A profile (`python -m cProfile -m pytest <test>`)
   shows the work of the test process. Count the processes that the test
   starts: each git process costs some milliseconds, and each start of the
   app costs about 4 s of CPU time.

Rules for a fast test:

- Wait for an event, not for a fixed time. For a long limit, use the
  virtual clock of `app/tests/helpers/jump_clock.py`.
- Do not assert a share of time or a count that depends on the load of the
  host.
- Set a large limit of the app (for example a commit count) to a small
  value in the test.
- Share only data that no test changes. `app/tests/conftest.py` shares the
  migrated database, the model catalogue and the tool schemas.
- To check the app source, use `trees_with` of
  `app/tests/helpers/source.py`. It parses only the files that hold the
  word.
