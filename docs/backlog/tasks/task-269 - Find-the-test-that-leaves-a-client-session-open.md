---
id: TASK-269
title: Find the test that leaves a client session open
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-25 06:29'
updated_date: '2026-12-29 17:23'
labels: []
dependencies: []
priority: low
type: bug
ordinal: 433000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-25 one full test run logged "Unclosed client session" with a UnixConnector that held one idle connection. The log came in test_machine_json_worker.py, but an earlier test of the same xdist worker made the session. That test now ignores earlier garbage. A trace of each session over all test files found no leak, so the fault depends on timing. A session that the app leaves open would hold a socket. One known fact: IncusClient opens a new session when a caller uses it after close(). test_the_start_converges_each_machine does this, but a later stop closes that session. This is not proven to be the cause.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The code that leaves the session open is known
- [ ] #2 The code closes the session, or the task says why it is harmless
<!-- AC:END -->
