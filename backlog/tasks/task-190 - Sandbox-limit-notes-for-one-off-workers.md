---
id: TASK-190
title: 'Sandbox: limit notes for one-off workers'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 02:25'
updated_date: '2026-12-09 10:11'
labels:
  - sandbox
dependencies: []
priority: low
ordinal: 233000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
code.test_invoke one-off workers get the wait note but no limit note. Map memory_limit, cpu_limit and timeout to the TASK-187 notes with the same constant wording.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 One-off worker results name the limit they hit, with the TASK-187 wording
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add worker_limit_note in sandbox/notes.py: map the worker stop reasons timeout, cpu_limit, start_cpu, memory_limit, processes and file_size to the TASK-187 notes. The memory and process notes name the setting that the one-off worker uses (sandbox.run_memory_mb, worker.processes).
2. Add the note to the result of a one-off run (failed run and failed start) in code/oneoff.py.
3. Unit test of the mapping; real sandbox test of a one-off run that passes its wall time and its CPU time.
4. Changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Added worker_limit_note (sandbox/notes.py): timeout -> wall_time, cpu_limit and start_cpu -> cpu_time, memory_limit, processes and file_size -> the hint notes (a worker names them also from the error text). The one-off notes name sandbox.run_memory_mb and worker.processes, the limits that a one-off worker uses. Tests: test_a_worker_stop_reason_has_the_note_of_its_limit, test_test_invoke_names_the_limit_it_hit (real bwrap run: wall time 2 s, CPU time 1 s). test_sandbox.py, test_code_turn_tools.py, test_code_chat.py: 185 passed, 5 skipped (root only).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
One-off worker results of code.test_invoke now carry the TASK-187 note of the limit they hit. Verified with a unit test of the mapping and a real sandbox run that passes its wall time and its CPU time.
<!-- SECTION:FINAL_SUMMARY:END -->
