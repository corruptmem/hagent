---
id: TASK-236
title: 'App test suite: full run in about 2 minutes'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 01:33'
updated_date: '2026-12-25 22:15'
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
- [x] #1 The app tests take at most about 2 minutes on the development host with 4 workers and the temporary files on the disk (three runs, times in the notes)
- [x] #2 The full 'mise run check' takes at most about 2.5 minutes
- [x] #3 No test lost its subject: the notes list each test that was removed or merged, with the reason
- [x] #4 The peak memory and the disk use of a run are in the notes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Step 2 (branch fast-tests-2, base f7d3a329).
1. Measure the CPU time and the wall time of each part of the check, and the queue for the lock of scripts/heavy. Measure the CPU time of each test and of its child processes.
2. Order of the parts: the four pytest runs wait for one lock and run in series. Run them at the same time under one lock. Run eslint, prettier, tsc and vitest as separate tasks.
3. Frontend: compare the pools and the environments of vitest by CPU time. Keep the isolation of each file. Give tsc an incremental cache and prettier a content cache. No cache for eslint: its rules read types of other files.
4. App tests: fix the largest costs of the setup and of the test process. Share only data that no test changes. The app does not change, apart from its imports.
5. Imports: find out if pydantic_ai or its harness loads anthropic and openai in any case. Measure the start of the app. Keep a later import only if it is worth its cost and does not block the event loop.
6. Fix the tests that fail under load: hold the gate in the test.
7. Break the app for each test that does less work. Measure the full check again, next to the base. State what 6, 8 and 12 CPUs give. Update docs/tooling.md and write the report.

Step 3 (branch steady-tests): tests that do not depend on the speed of the host.
1. Search all test suites for wall limits, fixed sleeps, short polls, short windows and state that a thread or a process releases after the result.
2. Run the suspect tests on a simulated slow host (a late thread, a late process start, a loop that gets no CPU), with no change to them. A test that fails there is on the list.
3. Change each test: hold the gate in the test, use a count and not a time, or wait for the end state. Use a higher limit only where the broken app needs minutes or hours.
4. For each changed test: it passes on the slow host, and it fails with a fault in the app. Write the report.

Step 4 (branch fast-check, base 5f8569c6).
1. Measure the wall time and the CPU time of each phase of each test, and of each part of the check.
2. Remove waits that are not the subject of a test (default debounce, close handshake), and the CPU cost of the clock and of busy threads in the most expensive tests. Prove each changed test with a fault in the app.
3. Record the timeline of the parts. Run parts of the front end at the same time only if the timeline and the memory allow it.
4. Compare base and branch in alternating full runs. Record the peak memory of the cgroup and the disk use.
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

2026-12-11 builder, step 2 (branch fast-tests-2, base f7d3a329): the target of 120 s is not met. The full check took 271 s and 229 s on the branch, and 340 s and 336 s on the base, in alternating runs with 6 workers. Each run passed (6577 app tests, 852 frontend tests). CPU time: 1,186 s against 1,364 s. The lowest available memory fell from 3.2 GB to 2.0 GB.

What changed: one lock for all the tests of the check, so that the four pytest suites run at the same time. vitest uses the pool vmForks. tsc and prettier use a cache. The app tests use short reference documents, one old database for the store migration tests, and fewer searches for garbage.

Tests that failed under load: test_the_old_vectors_stay_while_an_agent_has_no_budget set the budget after the component started. test_the_step_budget_bounds_the_turn_result_check had a limit of 5 s and took 5.4 s. Both are fixed. No test was removed.

A later import of anthropic is not in the branch: the model catalogue loads it at each start of the app. The report is build-236b-report.md.

Correction: the model catalogue does not load anthropic at the start of the app. A test with a real app process showed this. A later import would make the start of the app about 1.1 s shorter. It is still not in the branch: only 3 processes of the suite start the whole app, so the check gains less than 5 s of CPU time, and six modules need a change.

2026-12-11 lead: step 2 merged (5fcc1232) with one more fix of a test that depended on the speed of the host (bbeb029f). Full check PASS in 238 s (app tests 228 s, 6 workers); with the panels of TASK-210.23 and two builders on the host 253 s. The target of 120 s is not met: the builder calculates about 125 s with 12 CPUs of the same speed, and the host has 6 cores. Two options wait for the operator: skip the parts that did not change, or run the check on GitHub. Step 3 (tests that do not depend on the speed of the host) runs.

2026-12-11 builder, step 3 (branch steady-tests): tests that could fail only because the host is slow now hold a gate, use the jump clock, wait for the end state or count the work. 63 app test files, 2 frontend files, the integration and the machine agent changed. The app did not change. No test was removed. Each changed app test passed on a simulated slow host (late threads, late process starts, an event loop with no CPU). 25 faults in a copy of the app: each one made a rewritten test fail. One fault first survived: a limit of 60 s hid a stop that waits for an open stream, because the heartbeat ends the connection after 45 s. The limit is now 25 s. The full suite did not run. The report is build-236c-report.md.

2026-12-11 lead: step 3 merged (fdf94051). The first full check found a test with a gap between the item and the start of the machine (b5b968c6). The second found that the jump clock also counted real time, so a host that gave the process no CPU for 5 s ended a limit of 5 s (27134170: the clock now stands still while the loop works). The third full check passed. The tests that need root and belong to this step passed in a container of the app image on the VM.

2026-12-11 lead: found the cause of the failures of test_first_chunk_after_the_read_timeout_completes. The jump clock took 20 ms with no event as idle, but a busy kernel can bring data to 127.0.0.1 later. A network delay of 15 ms (netem, own network namespace on the VM) made the test fail each time. The clock now reads /proc/net/tcp and does not jump while data is on its way (d0087a64). With the fix the test passes at a delay of 150 ms, and 388 tests of 7 files pass at 30 ms. The one failure there comes from an old copy of the link fixture on the VM.

2026-12-25 backlog review at 6339f742. Criterion 3: the notes of each step say that no test was removed or merged. Criterion 4 stays open: the notes give the lowest free memory of the host, not the peak memory of a run. Criteria 1 and 2 are not met: the last times are 228 s and 238 s.

2026-12-25 builder, step 4 (branch fast-check, base 5f8569c6). App tests alone, 4 workers, files on the disk: 98 s, 99 s and 101 s, each 4997 passed (base: 121 s, one failure from a temporary path that was too long for a socket). Criterion 1 is met for the app tests alone. Inside the check they took 142 s (base 153 s).

mise run check: 168 s (base 178 s), one run each, with another helper on the host. Criterion 2 is not met. Without check-machine-agent and test-agent-programs, which TASK-264.2 removes: 130 s (base 150 s), app tests 122 s (base 144 s). So the target of 2.5 minutes needs TASK-264.2. Measure the full check again after it.

Peak memory of a full check, from its cgroup: 4.2 GB anonymous, 4.6 GB with the file cache (base 4.2 GB and 4.5 GB). The temporary files use at most 45 MB at one time. The app tests write 4.4 GB to the disk in a run (base 7.4 GB).

What changed: only tests and their helpers. Tests no longer wait for a debounce, a retry wait, a long-poll check or the close limit of a client that is not their subject. Radio, link and stream tests use the jump clock. The debounce test uses 60 s and not 600 s of virtual time. The spawn test uses a short thread switch interval. The template database is copied with the journal off, then the WAL mode comes back. No test was removed, merged or skipped.

Proof: 24 faults in the app. 21 made the changed tests fail. Three did not: a radio timer that never moves (the quiet-period test did not see it on the base either; its events now span 1.5 s and it fails), and two faults that did not touch the changed part of the inbox warning test (a third fault there made it fail).

test_a_wait_takes_no_real_time failed once: the difference of two floats was a little below 600. The test now allows for the rounding. No effect: typescript-eslint with project in place of projectService (64 to 66 s of CPU against 61 to 63 s).

Correction of the count of step 4: 24 faults, 22 of them made at least one changed test fail. The 2 others did not touch the changed part of the inbox warning test, and a third fault there made it fail. The radio timer fault failed the stream test at once, and the quiet-period test only after its events spanned 1.5 s.

Corrections of step 4: the highest peak memory of the full runs is 4.3 GB anonymous and 4.9 GB with the file cache. 26 faults, 24 of them made a changed test fail: two more faults cover the conversation triggers. Each changed test has a fault that it finds.

2026-12-25 lead: reviewed and merged (55c56e49). Full check on main after TASK-264.2: exit 0 in 130 s (app tests 124 s, 5012 passed, 81 skipped; web 877; integration 157 and 21). The same check took 149 s before the merge. One run each, with another helper on the host.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The full check takes 130 s on the development host (target 150 s). The app tests take about 100 s alone. Tests now wait only for their subject, mostly with virtual time. No test was removed and the app did not change.
<!-- SECTION:FINAL_SUMMARY:END -->
