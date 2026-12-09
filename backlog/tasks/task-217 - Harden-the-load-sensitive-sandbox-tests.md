---
id: TASK-217
title: Harden the load-sensitive sandbox tests
status: In Progress
assignee: []
created_date: '2026-12-09 06:34'
updated_date: '2026-12-09 10:25'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. CPU test: assert on the limit reason (SIGXCPU only from the kernel), drop the wall-clock bound.
2. Free-quota hint: reproduce under load, find the race, fix the cause.
3. test_n1 (lead note): prove the overlap of two agents with a long run that is still running when a short run ends, not with wall-clock windows.
4. Prove: 20 runs in a row of the three tests under a busy loop on each core.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Also flaky under load (full check 2026-12-09, passes alone): test_rules_python.py::test_n1_scratch_runs_of_one_agent_do_not_overlap.

2026-12-09 batch 4. Lead note: test_rules_python.py::test_n1_scratch_runs_of_one_agent_do_not_overlap added to the scope.
- CPU test: the wall-clock bound goes; limit cpu_time (SIGXCPU only from the kernel) proves the stop. Before the fix it failed 2 of 5 loaded runs (6.0 s and 10.3 s wall for 1 s CPU).
- n1: the overlap of two agents is proven by a short run of agent b that ends while a long run of agent a still runs (then cancel, wait for the folder). No time windows.
- Free-quota hint: not reproduced. In 40 loaded runs the quota run took 0.25-1.1 s and used_bytes was exactly the quota (1048576), limit None, hint file_size. Candidate cause, not proven: only a limit that stopped the run clears the hint (launcher: hint = None when limit is set). The quota watch counts disk blocks (disk_size) but RLIMIT_FSIZE bounds bytes, so a metadata block that ext4 writeback adds during the run (for example an extent block on a fragmented disk under heavy I/O) can push the walk over the quota and stop the run with workspace_quota. The test now asserts limit is None first and prints limit, seconds, used_bytes, exit code, notes and stderr, so the next failure names its cause. Product options for the lead: (1) RLIMIT_FSIZE = free quota minus a margin (for example 64 KiB) for metadata blocks; (2) keep the hint also when the watch stops the run.
- Proof: the three tests 20 runs in a row, each run a separate pytest process at nice 19 (heavy lock), with 2 busy loops per core (12 on 6 cores) at nice 0: 20/20 passed, load 10-15, on commit 91338ee2 (test code of ff0e4574). An earlier run on the uncommitted change: 20/20, load 11-16.

2026-12-09 fix round. Lead decision on the free-quota hint: option 2. launcher._result_hint keeps the hint when workspace_quota stops the run; every other limit still clears it. Tests: test_only_the_quota_watch_keeps_the_hint (unit) and test_a_quota_stop_after_a_file_size_error_keeps_the_hint (a real run: EFBIG, then the watch stops it). test_a_file_cannot_pass_the_free_quota accepts limit None or workspace_quota and still asserts the hint file_size. docs/api.md and changes/TASK-217.md updated.
- Review S1: test_n1 starts the short run of agent b only after the long run of agent a wrote its marker file, so one global lock would fail the test.
- Review N3: the CPU test spies on the launcher and asserts cpu_seconds == 1 in the launched limits.
<!-- SECTION:NOTES:END -->
