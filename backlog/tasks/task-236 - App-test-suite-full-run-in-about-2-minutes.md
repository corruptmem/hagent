---
id: TASK-236
title: 'App test suite: full run in about 2 minutes'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-11 01:33'
updated_date: '2026-12-11 02:21'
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
<!-- SECTION:NOTES:END -->
