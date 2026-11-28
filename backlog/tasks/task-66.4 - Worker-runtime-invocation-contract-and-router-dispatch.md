---
id: TASK-66.4
title: 'Worker runtime, invocation contract and router dispatch'
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 14:00'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.3 review (N7): EnvBuilder._switch keeps only one older build (previous). It removes the build before previous. Two builds in quick succession can remove a build that a worker still uses. Handle this here: for example, reload each worker before the second switch, or keep each build that a live worker uses.

From the TASK-66.3 re-review (R1): a cancel after the environment switch leaves code_envs.build behind the current link. Find the build in force from the current link, not from code_envs.build. (R2): a wheel can write files into the build root (<name>.data/data/). Never run a program in the build root without -I or -P.
<!-- SECTION:NOTES:END -->
