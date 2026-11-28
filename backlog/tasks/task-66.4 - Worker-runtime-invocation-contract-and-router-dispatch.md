---
id: TASK-66.4
title: 'Worker runtime, invocation contract and router dispatch'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 14:54'
labels:
  - code-first
dependencies:
  - TASK-66.3
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 81000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run code agent invocations in one warm worker per agent (design section 9): typed Invocation and Result, validity checks, run tree and reload points, limits (wall, CPU from the process CPU clock, CPU between invocations, memory, processes, output, worker life), on-failure result, and the router dispatch of `kind = code`. The worker is one process at nice 10 without SCHED_IDLE, as spike task-66.1 proposes. Record each invocation with commit SHA, dirty flag, times, output and fingerprinted failure.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 A warm invocation that does no tool call meets the latency target that the spike set
- [ ] #3 An edit of the working tree does not change the running code until a reload point
- [ ] #4 A failed import at a reload keeps the old worker running and records an error
- [ ] #5 An invocation over its wall or CPU limit stops the worker, ends with the on-failure result, and the next invocation gets a new worker
- [ ] #6 Invalid results (wrong type, unknown output key, bad value, missing response) are recorded with their validation errors
- [ ] #7 A test with a hostile symlink and a hard link in the tree proves that the app reads no file outside the tree (design section 5.4) (reload copy)
- [ ] #8 An idle worker stops after the idle time of the core, and the installation cap on resident workers holds
- [ ] #9 `Result.attention` is validated (at most 2000 characters) and recorded with the invocation
- [ ] #10 The worker runs at nice 10 without SCHED_IDLE; one-off sandbox runs keep nice 19 and SCHED_IDLE; a test checks the launch argv of both
- [ ] #11 A worker-only seccomp rule refuses fork, vfork and clone without CLONE_THREAD, and makes clone3 return ENOSYS; a test proves that a fork and subprocess fail in the worker, and that the base template imports (including ctypes.util.find_library) and its thread pools work
- [ ] #12 RLIMIT_AS of the worker is the memory per run (default 4096 MiB); RLIMIT_NPROC of the worker counts threads (default 32 plus 2 for bwrap)
- [ ] #13 The app meters CPU with the process CPU clock of the worker, not /proc/PID/stat; a worker over the idle_cpu limit between invocations stops with idle_cpu
- [ ] #14 The worker and test runs get MALLOC_ARENA_MAX=2, ARROW_DEFAULT_MEMORY_POOL=system, POLARS_MAX_THREADS=2 and RAYON_NUM_THREADS=2, and no other new variables
- [ ] #15 The disk guard and the quota walk run for the whole life of the worker, also between invocations, and each tick sets RLIMIT_FSIZE of the worker with prlimit to the lower of file_size and the free quota; a test with a thread that writes after its invocation returns proves the stop
- [ ] #16 At app start, after the HA link is up, the app starts at most max_workers workers, one at a time, most recently invoked agents first; other agents start on their first invocation
- [ ] #17 The processes hint pattern also matches "can't spawn .* thread" and "Resource temporarily unavailable (os error 11)", and a timeout with that hint gets the fingerprint thread_start
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Launcher and seccomp opt-ins: worker priority (nice 10, no chrt), worker seccomp rule (fork, vfork, clone without CLONE_THREAD refused; clone3 ENOSYS), the four allocator and thread variables, /repo bind with read-only protected-file binds, worker rlimits (AS = run memory, NPROC = processes + 2, CPU one day). One-off argv stays byte-identical. Extend the processes hint pattern.
2. Config: definition sub-model worker (processes, idle_cpu_seconds, idle_minutes, life_hours, life_invocations, output_kb); wall, CPU and memory from effective_limits. Setting max_workers (default 4). Refuse concurrency parallel for kind code. Frontend types, help and fixture.
3. Package hagent_app.code: contract (invocation data, Result validation with output specs, schema, sizes, attention), stdlib bootstrap, channel frames (4 MiB check before the body), run-tree copy (git ls-files, 5.4 reader without the mode rule, caps, refusals recorded by reason only, app-owned copies of protected files), worker process (CPU from the process CPU clock, guard loop for the whole life with disk guard, quota walk and prlimit FSIZE, idle_cpu, wall and CPU limits, output capture with cut), fingerprints (thread_start hint on timeout).
4. Runtime manager: one worker per agent, reload with old worker kept on import failure (event in code_repo_events), max_workers cap with LRU stop, idle stop, worker life, start at app start after the HA connection (most recent first, one at a time), env pinning (EnvBuilder keeps builds that live workers use, reload after a switch, build from the current link), import check on its own outer UID.
5. Records: table code_invocations (migration 1410 with an upgrade test).
6. Router dispatch of kind code behind code_agents; flag off keeps the current refusal; unsupported sources refused with a stable code; failure ends with on_failure (reason code_failed or invalid_result); path code.
7. Tests for each acceptance criterion with real bwrap where the host allows; docs (design.md, design-code-first.md, api.md); mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.3 review (N7): EnvBuilder._switch keeps only one older build (previous). It removes the build before previous. Two builds in quick succession can remove a build that a worker still uses. Handle this here: for example, reload each worker before the second switch, or keep each build that a live worker uses.

From the TASK-66.3 re-review (R1): a cancel after the environment switch leaves code_envs.build behind the current link. Find the build in force from the current link, not from code_envs.build. (R2): a wheel can write files into the build root (<name>.data/data/). Never run a program in the build root without -I or -P.

Build (TASK-66.4), commits 1f2d0c2, 1c07c65, a97d94b.

What was built:
- Package hagent_app.code: contract (invocation data as plain JSON until TASK-66.5; Result check with output specs, check_value, response type or JSON schema, 1 MiB, attention at most 2000 characters; fingerprints exception:, limit:, limit:thread_start:, invalid_result:, import:), stdlib bootstrap (sent with bwrap --file, run as /usr/local/bin/python3.14 -I, adds /env/lib/python3.14/site-packages and /code/src), channel (length checked against 4 MiB before the body, strict frame models), run tree copy, worker, runtime, records, component.
- Launcher: opt-in worker options (nice 10 without chrt, /repo bind with read-only protected-file binds after it, WORKER_ENV). One-off argv unchanged (the exact argv test of TASK-66.3 still passes). Worker seccomp rule: fork and vfork EPERM (x86_64), clone without CLONE_THREAD EPERM, clone3 ENOSYS. Processes hint extended.
- Worker: CPU from the process CPU clock (clock ID ((~pid)<<3)|2, Python has no clock_getcpuclockid). Host PID found through /proc/<chain>/task/*/children after ready. Guard for the whole life: disk every 0.1 s, CPU every 0.1 s (cpu_limit during an invocation, idle_cpu between), quota walk every 0.5 s with prlimit RLIMIT_FSIZE (soft and hard) = min(64 MiB, free quota). Output drained for the whole life; the bootstrap counts its stdout and stderr bytes, so the record waits for exactly that output.
- Runtime: one worker per agent, one invocation at a time; reload keeps the old worker until the new one imported, else event import_failed in code_repo_events (path and fingerprint, no file content); max_workers with LRU stop of an idle worker, starts one at a time; idle stop; life replacement; prestart most recent first.
- Router: kind code -> runtime when code_agents is on; refusal code_runtime_missing with the flag off (same code; new message); code_source_unsupported for test, chat, review, system, fork, parent and dry runs; failure -> on_failure with reason code_failed or invalid_result; path code.
- Config: definition sub-model worker (processes 32, idle_cpu_seconds 10, idle_minutes 30, life_hours 24, life_invocations 10000, output_kb 64). Wall, CPU and memory come from effective_limits (60 s, 30 s, run_memory_mb 4096 = RLIMIT_AS). Setting max_workers (default 4). parallel refused for kind code. Frontend types, form controls, help and fixtures.
- Migration 1410: invocations rebuilt with path code (rows, rowids and indexes kept, as in 1360); table code_invocations. Upgrade test test_migration_1410.py.
- Notes from earlier reviews: N7 - EnvBuilder.in_use (set to runtime.builds_in_use); _switch and cleanup keep each build of a live or starting worker. R1 - the build comes from EnvBuilder.current (the link), never from code_envs.build. R2 - no program runs in a build root; the worker uses the sandbox interpreter with -I. Import check runs on its own outer UID (sandbox_uids key <agent>/check), so it does not share RLIMIT_NPROC with the worker.

Interpretation of AC16: 'after the HA link is up' = the HA websocket is connected and get_config reports state RUNNING (at most 10 min wait), so the imports stay off the HA boot. With the flag off, no HA command is sent.

Tests: test_code_runtime.py (real bwrap workers on the host /usr: latency median < 100 ms direct and through router.invoke; edit vs reload; failed import keeps the old worker; wall and CPU limits with a new worker next; idle_cpu; quota stop by a thread after return; RLIMIT_FSIZE follows the quota; invalid results; attention; output cut; hostile symlink, folder symlink and hard link (no secret bytes in the run folder, records or events); protected files EROFS; fork, subprocess, posix_spawn, multiprocessing fail, threads, ThreadPoolExecutor and find_library work; control test: fork works with the one-off filter; env variables; launch argv of worker vs one-off incl. --as, --nproc=34, --cpu; flag off: no worker, no run folder, no record; cancel), test_code_component.py, test_migration_1410.py, test_code_envs.py (N7 pinning, check UID).

mise run check (TMPDIR=/dev/shm/hagent-66-4): passed - 2723 passed, 7 skipped; integration 51 + 10 passed; frontend 397 passed; ruff and strict mypy clean.

For the reviewer:
- Root-only parts are not tested here (host not root): allow_search (0711 on the repository root), allow_group_search (0710 root:group on the base), the chown of the run folder (root:group 0750/0640), uid_for for the worker, the check UID, and the kernel effect of --nproc. Only argv tests cover them. An in-image check (smoke-app) should start one worker as root.
- AC11 template part runs only on request: test_the_base_template_imports_and_its_thread_pools_work skips unless HAGENT_TEMPLATE_ENV names a build. I built the template once with EnvBuilder (network, separate uv cache) and ran it: numpy, pandas, polars, pyarrow, scipy, scikit-learn (threading back end), statsmodels.api, networkx, sympy and pydantic import and work; the worker had 11 threads.
- ctypes.util.find_library('c') returns None in the worker: its fallbacks start ldconfig or gcc as a child process, which the worker refuses. It does not raise.
- The cap can pass max_workers by one for a short time: during a reload the old and the new worker of one agent run together. A lower max_workers takes effect at the next start.
- A failed write of the outputs keeps the invocation ok; only the record error text holds it.
- The feature is one commit: the pre-commit mypy hook checks the untracked new package against each partial commit, so the planned slices could not pass it.
- Scope lines: mode is always live (shadow is TASK-66.7); the entry is agent:handle until TASK-66.6 reads agent.toml; reload points of this version are app start, a definition change and a new environment build (turn end, code.reload and commits come with TASK-66.8); no /shared/skills bind yet (TASK-66.12); no cancel frame (a cancel kills the worker).
<!-- SECTION:NOTES:END -->
