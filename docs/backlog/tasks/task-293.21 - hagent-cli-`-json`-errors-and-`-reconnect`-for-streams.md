---
id: TASK-293.21
title: 'hagent-cli: `--json` errors and `--reconnect` for streams'
status: To Do
assignee: []
created_date: '2026-12-30 04:52'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 538000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each service in a machine that calls `hagent-cli` from code. It must tell `inbox_full` from `conflict` (both exit 9) and read the seconds to wait. A service that follows `radio stream-records` loses the stream at each update of the app.

Today: an error is always text on stderr, also with `--json` (`components/hagent-cli/src/main.rs:37-45`). `table.rs:479` says "The program does not connect again after a cut connection: exit 3"; the last sequence number is only in the error text.

Size: small.

Source: code review of 2026-12-30, feature S21. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `--json`, an error is one JSON object on stderr with `code`, `message` and `retry_after`.
- [ ] #2 `--reconnect` resumes a stream after a cut connection with the last event ID, with a back-off.
<!-- AC:END -->
