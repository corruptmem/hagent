---
id: TASK-187
title: >-
  Sandbox: name the limit a run hit, cap tool thread pools, share headroom
  across runs
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 01:48'
updated_date: '2026-12-07 03:09'
labels:
  - sandbox
  - code-agents
dependencies: []
ordinal: 230000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code agents saw 'fork: retry: Resource temporarily unavailable', BlockingIOError EAGAIN in tests, and a Rust 'failed to spawn thread' panic in rg. Causes: RLIMIT_NPROC counts threads as well as processes; the memory rule cut the process limit to run_memory_mb // memory_mb (4); tools start a thread per CPU (rg, BLAS, rayon); and concurrent background runs of the same agent UID consume each other's headroom because each run's limit is its own limit plus the UID tasks at its start. The agent also got no hint which limit failed, so it could not adapt (fewer parallel runs, rg -j, fewer workers).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 When a run ends after hitting a limit (process or thread count, memory, CPU time, wall time, file size, output size), the tool result has a short [hagent] note that names the limit, its value, the observed use where known, and what the agent can change (for example run fewer commands at once, limit threads)
- [x] #2 The sandbox environment caps common thread pools (OMP, OpenBLAS, MKL, numexpr, rayon, and a ripgrep default) to a small number, overridable by the command
- [x] #3 Concurrent runs of the same agent cannot starve each other: the process headroom is shared or reserved so that a run gets at least its own limit, or the second run waits or is refused with a clear note
- [x] #4 Threads no longer reduce the process limit through the memory rule, or the rule and the docs explain the count clearly; docs/api.md and the design match
- [x] #5 Tests cover each limit note, the thread caps and two concurrent runs
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Notes: new sandbox/notes.py with limit_note(): one constant template per limit (processes, memory, cpu_time, wall_time, file_size, output, killed), with the setting names and values and the observed peak where known. _result, _tree_result and test_runs._notes use it; the generic 'stopped at the limit' note goes.
2. Hints: add the incident texts (rg 'failed to spawn thread', OpenBLAS pthread_create, Python can't start new thread). The processes hint also applies to a run with exit 0.
3. Observed use and memory: the launcher samples the process tree of the chain (/proc, every 0.5 s): peak tasks and peak private resident memory (RssAnon). run_memory_mb becomes the resident memory bound of one run: the launcher stops the run with limit memory above it.
4. Memory rule: effective_limits no longer lowers processes by run_memory_mb // memory_mb. New defaults: processes 128 (range 1 to 1024); memory_mb 1024 and run_memory_mb 4096 stay.
5. Thread caps: SANDBOX_ENV caps OMP, OpenBLAS, MKL, numexpr, vecLib (1), rayon, polars, tokio (2). The caller env wins in test runs. The test-run prelude writes a ripgrep config with --threads=2 and sets RIPGREP_CONFIG_PATH as a default.
6. Shared headroom: one lock per outer UID key for every one-off run (workspace, scratch, tree, one-off worker), with a note when a run waited over 1 s. A command reserves the full allowance of the worker (max of the UID tasks at start and worker.processes + 3). The live worker gets room for one command (sandbox.processes + 2) on its own limit.
7. Tests for notes, hints, env, prelude, limit arithmetic, lock wait. Docs: design.md 19.1, design-code-first, api.md, DOCS.md, help.ts. Changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in ac26ef05. Notes: sandbox/notes.py (constant wording per limit). Hints: rg panic, OpenBLAS, Python thread texts, process hint also on exit 0. Launcher samples the process tree (tasks, RssAnon) every 0.5 s; run_memory_mb is now the private memory bound of a run and no longer lowers processes; default processes 128, range 1 to 1024. THREAD_ENV for every run; test runs cap rg via a config file in /tmp. Sandbox.uid_lock: workspace runs, commands and one-off workers of one UID take turns, with a wait note; scratch runs keep a separate lock namespace (rule fast path). Commands reserve the worker allowance; the worker holds room for one command. Tests: touched files pass (836 passed, 10 skipped: root-only or template env). Frontend npm run check passes. Not moved to Done: the lead reviews.

Round 2 (review fixes, commit df607218):
- B1: the launcher counts RssAnon + VmSwap. A sampler thread samples each run every 0.1 s and kills the chain itself, off the event loop. Defaults: processes 48, run_memory_mb 2048. The kernel bound of a run stays processes x memory_mb of address space (48 GiB); no K rule, because K = 4 gives 8 tasks again. The host guard is TASK-189.
- S1: on exit 0 only the spawn texts give a process hint. Hint notes say probably.
- S2: the worker guard stops a worker above worker.processes threads. A command reserves exactly the worker allowance.
- S3: rg config text corrected (a missing file gives a warning, not a failure).
- S4: rule runs use the outer UID key <agent>/rule. SCRATCH_LOCK is gone.
- S5: a run waits at most its wall time for the UID lock, then fails with sandbox_busy.
- S6: a code agent has no analysis workspace, so sandbox.run refuses it (unavailable) before a run. A test pins it.
- Nits: Limits.processes 48, UID locks pruned, a memory stop is not reported as killed.
- The worker address space follows run_memory_mb, so the default worker goes from 4096 to 2048 MiB.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review and fix rounds; full check passed; released in 0.5.60.
<!-- SECTION:FINAL_SUMMARY:END -->
