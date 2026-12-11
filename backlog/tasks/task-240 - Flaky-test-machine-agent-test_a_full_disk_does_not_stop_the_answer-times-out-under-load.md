---
id: TASK-240
title: >-
  Flaky test: machine agent test_a_full_disk_does_not_stop_the_answer times out
  under load
status: To Do
assignee: []
created_date: '2026-12-11 23:59'
labels:
  - test
  - machine
dependencies: []
ordinal: 344000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The full check of 2026-12-11 at 0c330b6d failed once: machine-agent/tests/test_agent.py::test_a_full_disk_does_not_stop_the_answer hit the 20 s limit of _until while the app tests ran in parallel. Alone it passes in 2.5 s (5 of 5 runs). No code of machine-agent changed since the last green check. Find what waits (the lost ack and the full disk path), and make the test independent of the host load.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The cause of the wait under load is named in the notes
- [ ] #2 The test passes 50 times in a row during a full app test run
<!-- AC:END -->
