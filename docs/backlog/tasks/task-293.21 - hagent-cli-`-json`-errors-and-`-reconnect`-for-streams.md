---
id: TASK-293.21
title: 'hagent-cli: `--json` errors and `--reconnect` for streams'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:52'
updated_date: '2026-12-30 19:26'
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
- [x] #1 With `--json`, an error is one JSON object on stderr with `code`, `message` and `retry_after`.
- [x] #2 `--reconnect` resumes a stream after a cut connection with the last event ID, with a back-off.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "cli"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
With --json, an error of hagent-cli is one JSON object on stderr. The radio streams have --reconnect: it goes on after the last record, with a growing pause, and it stops on errors that a retry cannot cure. Proof: cli.rs and test_hagent_cli.py. Reviewed by a model of another company. A script that reads the text of an error with --json must change. On main in bb2770cb.
<!-- SECTION:FINAL_SUMMARY:END -->
