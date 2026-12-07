---
id: TASK-187
title: >-
  Sandbox: name the limit a run hit, cap tool thread pools, share headroom
  across runs
status: To Do
assignee: []
created_date: '2026-12-07 01:48'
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
- [ ] #1 When a run ends after hitting a limit (process or thread count, memory, CPU time, wall time, file size, output size), the tool result has a short [hagent] note that names the limit, its value, the observed use where known, and what the agent can change (for example run fewer commands at once, limit threads)
- [ ] #2 The sandbox environment caps common thread pools (OMP, OpenBLAS, MKL, numexpr, rayon, and a ripgrep default) to a small number, overridable by the command
- [ ] #3 Concurrent runs of the same agent cannot starve each other: the process headroom is shared or reserved so that a run gets at least its own limit, or the second run waits or is refused with a clear note
- [ ] #4 Threads no longer reduce the process limit through the memory rule, or the rule and the docs explain the count clearly; docs/api.md and the design match
- [ ] #5 Tests cover each limit note, the thread caps and two concurrent runs
<!-- AC:END -->
