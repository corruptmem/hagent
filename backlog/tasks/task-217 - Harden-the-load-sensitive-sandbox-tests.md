---
id: TASK-217
title: Harden the load-sensitive sandbox tests
status: To Do
assignee: []
created_date: '2026-12-09 06:34'
updated_date: '2026-12-09 06:55'
labels:
  - tests
dependencies: []
priority: low
ordinal: 278000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
In the full check after the TASK-208.4 merge (load 6-8, tests at nice 19) two sandbox tests failed and passed alone: test_sandbox.py::test_cpu_time_limit_stops_the_run (a 1 s CPU limit took 5.2 s wall; the test asserts under 5 s) and test_sandbox.py::test_a_file_cannot_pass_the_free_quota (limit_hint None instead of file_size). Make them robust under load: assert on CPU time or the limit reason, not wall-clock seconds; find the race in the free-quota hint.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Both tests pass 20 runs in a row while the host is loaded (for example with a parallel stress run)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Also flaky under load (full check 2026-12-09, passes alone): test_rules_python.py::test_n1_scratch_runs_of_one_agent_do_not_overlap.
<!-- SECTION:NOTES:END -->
