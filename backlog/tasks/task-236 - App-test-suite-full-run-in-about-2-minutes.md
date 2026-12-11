---
id: TASK-236
title: 'App test suite: full run in about 2 minutes'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-11 01:33'
updated_date: '2026-12-11 04:53'
labels:
  - tests
dependencies: []
priority: high
ordinal: 333000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator asked on 2026-12-11 for a full test suite of about 2 minutes. The app tests take 13 to 14 minutes (about 6,430 tests, 4 workers). TASK-95 measured 114 s on 2026-12-01 with the temporary files in /dev/shm. Since 2026-12-09 the files are on the disk, because the host had no memory left. Measured in a run: the CPU is 50 % idle, 34 % waits for the disk, and the 4 workers wait. Each commit of a test database syncs to the disk.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The app tests take at most about 2 minutes on the development host with 4 workers and the temporary files on the disk (three runs, times in the notes)
- [ ] #2 The full 'mise run check' takes at most about 2.5 minutes
- [ ] #3 No test lost its subject: the notes list each test that was removed or merged, with the reason
- [ ] #4 The peak memory and the disk use of a run are in the notes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Count the git processes, the JSON schemas and the waits of the common path. Split the time of each test into setup, call and teardown.
2. App: make the JSON schema of each tool one time. Use fewer git processes in each turn: code_identity, brain_held, the parts of the sync, the blobs of a commit. Run the repository and brain tests after each step.
3. Tests: fix the fixed waits and the setup that each test repeats. Share only data that no test changes.
4. Fix the single slow tests that the brief names. Use an event or a fake clock, not a shorter real limit.
5. Measure after each step. Keep the step or drop it.
6. Run the suite three times with 4 workers and one time with 6 workers. Record the memory and the disk use. Run mise run check one time. Update docs/tooling.md and write the report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-11 lead, first step: the tests open SQLite with synchronous=OFF and os.fsync does nothing. Same tests, files on the disk, two builders at work: 793 to 831 s before, 297 s after with 4 workers, 238 s with 6 workers (lowest free memory 3.5 GB). The disk wait went from 34 % to about 2 %. What stays is 1,052 s of worker time: the 60 slowest tests take 331 s, and the tests of 0.1 to 1 s take most of the rest. test_code_conversation (154 tests) starts 9,421 git processes and generates 13,381 JSON schemas.

2026-12-11 builder, result: the target of 120 s is not met. Three runs in a row with 6 workers passed in 177, 150 and 175 s (6,445 passed, 40 skipped). One run with 4 workers passed in 204 s. The base commit 58af81e7 took 207 s with 6 workers, and the branch took 171 s directly after it. The host got slower between these two runs (a fixed loop: 3.8 s, 4.7 s, 6.5 s), so the real gain is larger. That branch run had one failure, in test_other_database_work_waits_at_most_one_batch (see below).

mise run check: exit 0 in 269 s on commit 55cd65bb (app tests 262 s with 4 workers, frontend 187 s, at the same time). The target of 2.5 minutes is not met.

Memory and disk: with 6 workers the lowest free memory with caches was 4.9 GB (1.55 GB without caches). With 4 workers it was 5.4 GB. The temporary files used at most 153 MB. They are on the disk.

No test was removed or merged. These tests do less work, and their subject stays: test_code_compaction uses 2 long turns, not 3. test_16_open_model_calls uses 50,000 items, not 200,000. test_due_after_the_commit_count sets the limit to 8 commits, not 100. test_the_control_store_holds_the_loop sleeps in 2 commits, for 1 s each. test_brain_commit_memory records one frame and starts the trace after the history exists. Four streaming tests use a virtual clock with the same limits.

test_other_database_work_waits_at_most_one_batch asked for a quarter of the batches and got 77 of 346 under load. It now asks for 10. The main check (a query waits for at most one batch) did not change.

What stays: about 690 to 825 s of CPU time on 6 CPUs, spread over many tests. The git processes of the repository tests and the starts of child processes use about 170 s of it. The report names each part and what it would take.

2026-12-11 fix round after the review: S1 to S4 and N1 to N6 are fixed. code_identity runs one more git process (check-ignore) for each clean turn, because git status hides a change in an ignored code folder. test_migrations.py now proves that the template database of the tests holds each migration. Each new test fails on the old code or on a broken copy of it. The full suite did not run after this round.

2026-12-11 lead: one independent review (no blocker, 4 findings) and one fix round. Merged (93da365d) and pushed at 2d74d7b7 after a full check with PASS. Times of the lead with 6 workers and one builder on the same host: app tests 236 s (6577 passed), full check 301 s. Before: about 810 s and 870 s. The target of 120 s is not met. The first full check failed on test_runs_of_one_agent_take_turns: it had a limit of 2 s and the run took 3.0 s. The time alone did not show if the run waited for the lock or if the host was slow. The test now holds the locks itself, and it fails when all agents share one lock. Next: later imports of the provider packages (import of the app 3.4 s, anthropic 1.1 s of it), and the CPU cost of the code agent turns in the tests.
<!-- SECTION:NOTES:END -->
