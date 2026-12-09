---
id: TASK-189
title: 'Sandbox: host memory guard stops the largest run under memory pressure'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 02:25'
updated_date: '2026-12-09 11:07'
labels:
  - sandbox
dependencies: []
ordinal: 232000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Per-run limits cannot protect the HA host when several agents run at once (each can have a live worker, a command and a one-off worker). Read /proc/pressure/memory or MemAvailable and stop the largest sandbox run (with a limit note) when the host runs short. Found in the TASK-187 review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The guard stops the largest sandbox run when host memory available or pressure passes a threshold, and the agent gets a memory note
- [x] #2 Thresholds are settings with safe defaults; tests cover the decision
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. sandbox/host_guard.py: a thread reads MemAvailable and PSI full avg10 each second; when short, one /proc scan for all guarded runs, SIGKILL to the process group of the run with the most private memory (at least 64 MiB). Cool-down 5 s; a second pressure stop needs one reading below the threshold. Missing PSI: MemAvailable only.
2. Guarded runs: workspace runs, commands in a working tree, one-off workers. Not live workers, rule runs, env checks or the probe (a stop there would count as a code or rule failure and could start a fix wake or a rollback).
3. New limit host_memory with a TASK-187 style note.
4. General, operator-only setting sandbox_memory_guard {min_available_mb 256, pressure_percent 20}; 0 turns a check off. GET api/sandbox shows the thresholds and the stop count.
5. Frontend form on the general tab, docs (api.md, design.md 6.3 and 19.1), changelog.
6. Tests: pure decision tests with fake readings (no real memory), real bwrap runs: a workspace run and a one-off worker stop with the note; a scratch run does not stop.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented as planned. Decision: the guard never stops a live worker or a rule run. A host stop is not the fault of the agent code, but the live path records it as a failed invocation (code_failed) and can start a fix wake or a rollback (design 7.5). A new failure kind for that would need a migration and changes to the waker, the router fallback and the records. So the live worker gets no host_memory note: it is bounded by its own address space limit (sandbox.run_memory_mb) and the kernel OOM score. AC #1 holds for the guarded runs. Tests: tests/test_host_guard.py (11 decision and setting tests, 2 real bwrap runs), test_the_host_memory_guard_stops_a_one_off_worker (test_code_turn_tools.py), frontend Settings.test.tsx. Cross-cutting and touched tests: 483 passed, 7 skipped (root only); rules and envs 76 passed; frontend npm run check 669 passed; mypy 606 files clean.

Review fix: only a pressure reading re-arms the pressure check. Before, a tick with cause 'available' re-armed it while the pressure was still high, so a stale avg10 could stop a second run. New test test_a_stop_for_available_memory_also_needs_the_pressure_to_fall. Checked: the guard thread reads the setting through SettingsService.stored, a plain dict read (no loop, no DB). test_host_guard: 14 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added a host memory guard thread that stops the one-off sandbox run with the most memory when the host is short (MemAvailable or PSI full avg10), with the limit host_memory and a note. Thresholds are the general, operator-only setting sandbox_memory_guard (256 MiB, 20 %). Live workers and rule runs never stop. Verified with fake-reading decision tests and real bwrap runs.
<!-- SECTION:FINAL_SUMMARY:END -->
