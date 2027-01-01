# Tooling: type checkers and test times

This note records why hagent uses two type checkers, and where each one
runs (TASK-212). It also records the time of the app tests and how to find
a slow test (TASK-236).

## Default agent

`mise run check-agent` runs as part of `mise run check`. It uses the Python
3.13 project and lock file in `components/default-template/agentd`. It runs
Ruff, strict mypy and the tests of the agent with four workers.
The image build and its content test are separate tasks. See the
[default template](../components/default-template/README.md).

## The two checkers

- **mypy** is the reference type checker. It runs in strict mode with the
  Pydantic plugin. `mise run typecheck` runs it, and `mise run check` runs
  that task. It checks `components/hagentd/src` and
  `components/hagentd/tests`.
- **ty** is a fast type checker from Astral. The pre-commit hook runs it
  (`uvx ty@1.3.0 check --error-on-warning`). `[tool.ty]` in
  `pyproject.toml` sets its scope: `components/hagentd/src`.

On kraken, start heavy checks with the development workflow's `mem-watch`
command. It monitors available memory while the checks run.

## Measurements

Measured on 2026-12-09, on the same host. ty is version 1.3.0.

| Check | Files | Time | Peak memory |
| --- | --- | --- | --- |
| mypy strict, cold (empty cache) | 647 | 68.5 s | 1.41 GB |
| mypy strict, warm (incremental cache) | 647 | 2.5 s | 0.21 GB |
| ty, no cache | `components/hagentd/src`, `client/src` | 1.0 s to 2.9 s | 0.37 GB |

The measured files included `client/src`, which TASK-261.5 removed.
The cold mypy run used the former `typecheck` lock at the lowest CPU priority.
An earlier measurement on a new worktree gave 35 s and 1.08 GB. A new
worktree has no mypy cache, so its first commit pays the cold time.

ty does not check `components/hagentd/tests` yet. On 2026-12-09 it reported 354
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

## The time of the full check

Measured on 2026-12-11 with 6 test workers (`HAGENT_TEST_WORKERS=6`). The
runs alternated: branch, base, branch, base. "Base" is commit `f7d3a329`.

| State | Wall time | CPU time | Lowest available memory |
| --- | --- | --- | --- |
| Base | 340 s, 336 s | 1,385 s, 1,344 s | 3.2 GB |
| One lock, less work | 271 s, 229 s | 1,189 s, 1,183 s | 2.0 GB, 2.7 GB |

Both rows exceeded the 120 s target. In the branch run, the check held one
lock for all test suites and ran the suites in parallel. Each Python suite
used one process except for the app. The type checks used a separate lock.

TASK-264.2 removed the machine agent and its tests after these measurements.

The CPU time of each part alone, with a warm cache where a cache exists:

| Part | CPU time |
| --- | --- |
| App tests, 6 workers | 740 s to 760 s (base: 780 s to 930 s) |
| vitest | 105 s (base: 200 s to 250 s) |
| eslint | 70 s to 85 s |
| Tests of the machine agent | 32 s |
| Integration tests, two suites | 30 s |
| tsc | 4.5 s (no cache: 19 s) |
| prettier | 2 s (no cache: 13 s to 20 s) |
| mypy, three projects | 3 s (no cache: 112 s) |
| ruff | 2 s |

**Two CPU times are comparable only at the same load.** The virtual machine
shares the 6 cores (12 threads) of its host with other guests. One fixed loop
needs 2.7 s of CPU time when 1 to 3 processes run, and 3.8 s to 4.7 s when 6
run. The 6 CPUs thus do the work of about 4.

Caches and isolation:

- vitest uses the pool `vmForks`. Each test file gets a new window, new
  globals and new modules, but not a new process. `process.env` and the
  objects of the Node modules are shared between files.
- tsc and prettier keep a cache in `components/web/node_modules/.cache`. The
  cache of prettier compares the content of a file.
- ESLint checks types across files. Its cache can reuse a result when the
  file stays the same and an imported type changes.
  [ESLint cache behavior](https://eslint.org/docs/latest/use/command-line-interface#--cache)

### Update of 2026-12-25

Measured with 4 test workers on the same host. Another worktree ran tests at
the same time. "Base" is commit `5f8569c6`. "Branch" is `bee8337a`. Each value
is one run, and the runs alternated.

| Check | Base | Branch |
| --- | --- | --- |
| `mise run check` | 178 s | 168 s |
| The app tests in it | 153 s | 142 s |
| The check without the default agent | 150 s | 130 s |
| The app tests in it | 144 s | 122 s |

"Without the default agent" is the check without `check-machine-agent` and
`test-agent-programs`. TASK-264.2 removes these two parts.

The app tests alone took 121 s on the base. One test failed in that run,
because the path of the temporary folder was too long for a socket. On the
branch they took 98 s, 99 s and 101 s.

The memory of a full check has a peak of 4.3 GB (4.9 GB with the file cache).
This is the highest value of three runs.
The temporary files use at most 45 MB at one time. The app tests write 4.4 GB
to the disk in a run (base: 7.4 GB).

On the base, the tests used 414 s of worker time and 258 s of CPU time. So the
workers waited for about 156 s. This was the largest cost that a change of the
tests could remove. A small number of tests waited for a time that was not
their subject: a default debounce of 5 s, a retry wait of 1 s, or
the close limit of a client. Each such test holds one of the 4 workers. A list
of the tests with the largest difference between wall time and CPU time finds
them.

### Current check (TASK-280)

`mise run check` runs its parts in parallel. Pytest-xdist starts separate
processes called workers. The app uses 8 workers, and 16 on kraken (see "The
number of test workers"). The HA 2026.10 and
2026.11 integration suites run at the same time with 8 and 2 workers,
respectively. The four front-end checks run as separate tasks. ESLint uses
2 threads and checks every file. Vitest uses one worker for each 5 CPUs, at
least 3 and at most 8. The CLI channel tests use one process. The default agent
runs its type check and tests in parallel as one more mise task. Its tests use
one worker for each CPU, at least 4 and at most 10.

Set `HAGENT_TEST_WORKERS` to change the app worker count. Set
`HAGENT_INTEGRATION_WORKERS` to set the worker count of each integration
suite. Set `HAGENT_AGENT_WORKERS` and `VITEST_MAX_WORKERS` to change the
other two counts. Use zero to run a Python suite in one process. On a small host, run
`HAGENT_TEST_WORKERS=4 HAGENT_INTEGRATION_WORKERS=0 mise run -j 1 check`
to reduce the worker counts and run the check tasks in sequence.

Mise puts pytest temporary files in `/var/tmp` by default. On kraken,
`/tmp` is a 32 GB memory-backed file system shared by all users. Set
`PYTEST_DEBUG_TEMPROOT=/tmp` when it has enough free space for the tests.

Two changes cut CPU time with no change to a test:

- The HA test plugin turns on the debug mode of asyncio. In this mode, asyncio
  records the stack of each task and future. The HA 2026.10 suite loads the
  pytest plugin `short_stacks`, which keeps 2 frames of a stack. The plugin
  must load before asyncio, so the task uses `python -m pytest -p short_stacks`.
  A run without the plugin works, and uses more CPU time.
- Testing Library prints the DOM for each failed try of `findBy` and `waitFor`.
  `components/web/src/test/setup.ts` prints no DOM for a try. The last error of
  a test still has it.

## The start of the app and of a test file (TASK-280.2)

Each test process imports the app before its first test, because `conftest.py`
imports it. Pydantic AI was the largest part of this import. The app needs it
only for the model catalogue and for the import of a skill. So no module of the
app imports it at its top now. The start of the providers loads it in a thread.
This import stops the event loop for at most 62 ms at a time.
The start of the app waits for it, so a real start takes as long as before.

Measured on kraken on 2026-12-31 at a load of about 60 on 40 CPUs. The values are
medians of 5 runs, before and after in turns. The suite has 2 runs.

| CPU time | Before | After |
| --- | --- | --- |
| Import of the app | 3.4 s | 1.7 s |
| Import, and make its components | 5.2 s | 3.0 s |
| `pytest tests/test_changelog.py` | 3.8 s | 2.6 s |
| Load of the whole suite in one process, with no test | 10.5 s | 10.5 s |

The load of the whole suite is the same, because a test file imports Pydantic AI.
The rest of this load has many small parts: the search of pytest for tests, the
test modules and the model classes of the app. No single part is above 0.6 s.

## The number of test workers (TASK-280.2)

Measured on kraken (40 CPUs) on 2027-01-01 with the app tests alone, commit
`b136161f`. The computer was busy with other work for the whole time: the lowest load in
38 minutes before the runs was 28. So these are not the times of a quiet computer.
The order was 16, 24, 32, 32, 24, 16. All runs passed.

| Workers | Wall time | CPU time | Peak memory | Mean load |
| --- | --- | --- | --- | --- |
| 16 | 143 s, 115 s | 834 s, 677 s | 5.0 GB, 5.0 GB | 49, 63 |
| 24 | 123 s, 112 s | 892 s, 787 s | 6.7 GB, 6.4 GB | 61, 68 |
| 32 | 114 s, 116 s | 904 s, 918 s | 8.1 GB, 8.5 GB | 65, 66 |

The peak memory is the sum of the proportional memory of all processes of the run,
read every 2 s.

- 32 workers are not faster than 24. They use more CPU time and more memory.
- The means of 24 and 16 workers differ by 12 s. The two runs with 16 workers differ by
  28 s. So these runs do not prove that 24 is faster.
- Each more worker costs about 10 s of CPU time, the time to load the suite, and about
  0.2 GB.

So kraken keeps 16 workers. The full check also runs the other suites at the same time,
so the app tests do not have all CPUs. A run on a quiet computer can show that 24 is
better. The default stays at 8 for a small host.

## How to find a slow test

1. Run the suite with a report:
   `mise run test -- --durations=40 --junitxml=<file>`.
   `--durations` lists the slowest steps. The report has the time of each
   test, so you can also add the times for each file.
2. Run the slow test alone with `--durations=0`. The output splits the time
   into setup, call and teardown. A test that is fast alone waited for the
   CPU in the full run.
3. Find what the time is. A profile (`python -m cProfile -m pytest <test>`)
   shows the work of the test process. Count the processes that the test
   starts: each git process costs some milliseconds, and each start of the
   app costs about 3 s of CPU time.

Rules for a fast test:

- Wait for an event, not for a fixed time: `wait_until` of
  `components/hagentd/tests/helpers/wait.py`. Use `polls()` for a poll loop that
  awaits. A count of tries is a short time limit.
- For a long limit of the app, use the virtual clock of
  `components/hagentd/tests/helpers/jump_clock.py`. It gives the seconds that
  the app waited. It does not know another process: there, let only the one call
  that must reach the limit have a short limit.
- To test that something is *not yet* done, hold it. Use a gate (an event or
  a file) that only the test opens. Do not use a sleep.
- After an end, wait until a thread, a task or a process is gone. It can
  release its data a moment later.
- Do not assert a share of time or a count that depends on the load of the
  host.
- To test a cost, count the work: the calls, the bytes or the SQL
  statements. To test that work leaves the event loop free, compare the
  thread. Where no count is possible (the frontend render), use the CPU time.
- Set a large limit of the app (for example a commit count) to a small
  value in the test.
- Set a wait of the app that is not the subject of the test to a small value.
  Examples are `BUSY_WAIT_SECONDS`, `ALIVE_SECONDS` and the debounce
  (`set_limits` of `components/hagentd/tests/helpers/scheduling.py`).
- A fake server or client must not hold the end of the test. Let its handler
  wait for an event, and set the event in the teardown.
- Share only data that no test changes. `components/hagentd/tests/conftest.py`
  shares the migrated database, the model catalogue and the tool schemas.
- Do not limit a step to a few seconds of wall time. Two limits exist in
  `components/hagentd/tests/helpers/wait.py`. `WAIT_SECONDS` (25 s) is for an
  event that comes at once. It is below the timers of 30 s of the app, because
  such a timer can do the work of a lost event. `HANG_SECONDS` (60 s) is for a
  step that takes minutes or hours when the app is broken. Make that case long:
  for example `sleep 3600` and not `sleep 30`.
- For a check with a step budget, check the budget itself
  (`check_step_budget` of `components/hagentd/tests/helpers/wait.py`).
- Run an experiment with a memory limit:
  `systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0 <command>`.
- To check the app source, use `trees_with` of
  `components/hagentd/tests/helpers/source.py`. It parses only the files that
  hold the word.
