---
id: TASK-241.3
title: 'Machine channel: read HA long-term statistics in the read scope'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-12 18:34'
updated_date: '2026-12-25 21:08'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 352000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent can call ha.get_statistics (HA long-term statistics, recorder/statistics_during_period). The machine channel refuses the WebSocket statistics commands (design-machine.md section 5.2), so the runner gives no_machine_equivalent. A ported repository that reads statistics then falls back to other data in silence and does not behave as the live agent. Add a statistics read to the channel, with the read-scope check, and map ha.get_statistics to it in the runner.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The channel gives HA long-term statistics for statistic IDs in the read scope, with the same arguments and result shape as the code-harness tool ha.get_statistics
- [x] #2 A statistic ID outside the read scope is refused and never reaches HA; a test proves it
- [x] #3 The runner maps ha.get_statistics to the channel path; a runner test covers it
- [x] #4 docs/design-machine.md section 5.2 and section 20.10 match the code
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add the HA WebSocket command recorder/statistics_during_period to the channel (HAGateway.statistics, ha_routes). HA has no REST path for statistics.
2. Check the arguments with the rules of ha.get_statistics of the code harness. Refuse each other key.
3. Refuse the whole command when one ID is outside the read scope (check_read), with an audit row, before HA gets a command.
4. Map ha.get_statistics to the command in the runner transport.
5. Tests: channel (shape, scope refusal, bad arguments, level none) and runner (mapping, errors, no WebSocket).
6. Update design-machine sections 5.2, 20.5 and 20.10, and the transport docstring.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build 2026-12-12 (branch machine-stats):
- Channel: the HA WebSocket takes recorder/statistics_during_period (HAGateway.statistics). HA has no REST path for statistics, so the channel adds no REST path. docs/api.md does not change.
- Arguments: statistic_ids (1 to 50 entity IDs, no colon), start_time, end_time, period (5minute, hour, day, week, month; default hour). The channel refuses each other key, also types and units, with invalid_format. So the answer has the form of ha.get_statistics of the code harness.
- Scope: check_read of the code harness. One ID outside the read scope refuses the whole command with unauthorized (scope_denied). HA gets no command. The audit log records a denied row. The history path filters instead; the statistics path does not.
- The app reads HA in pages (paging.statistics, INLINE_TOTAL). The answer holds only the asked IDs.
- Runner: ha.get_statistics sends the command on the HA WebSocket of the child. unauthorized becomes scope_denied. unknown_command (an app before this task) becomes no_machine_equivalent. With no WebSocket the call fails with ha_unavailable: there is no REST fallback. output_file still gives no_machine_equivalent.
- Tests: app/tests/test_machine_ha.py (4 statistics tests), machine-agent/tests/test_runner.py (mapping, 3 error cases, no WebSocket).
- Docs: design-machine 5.2 (table row, rules, out-of-subset list), 20.5 (table and no_machine_equivalent list), 20.10 (no REST fallback).

Follow-up: the runner waits up to 75 s (TIMEOUT of the REST reads) for the statistics command, not the 30 s of the socket. design-machine 20.10 names the HA WebSocket codes that the code sees for a refusal (only unauthorized becomes scope_denied).

Review fixes 2026-12-12 (review-241.3 findings 1 to 4):
- Finding 1: each statistics read of the channel WebSocket runs in a task of its own (ha_routes._Session._start_read). The other commands of the connection do not wait for it. At most 2 reads run at the same time on one connection (MAX_STATISTICS_READS); a third gets rate_limited. One paged read stops after 60 s (ha_api.STATISTICS_LIMIT) with upstream_error. The runner waits 75 s (transport.STATISTICS_TIMEOUT). An app test reads the runner value and checks that the app limit is at least 10 s lower. Test: a call_service sent during a slow statistics read gets its answer first.
- Finding 2: the runner checks statistic_ids (list of 1 to 50 entity IDs, pattern of the code harness) and period (the five values; None and empty text are refused) before it sends a command. A bad argument gives invalid_arguments, not call_failed.
- Finding 3: design-machine 20.10 names no_channel for a socket that closes or does not answer, and the argument check of the runner. 5.2 describes the task per read, the cap and the 60 s limit.
- Finding 4: a message whose type is not a text gets invalid_format before the lookup. The connection stays open. Test added.

2026-12-25 backlog review at 6339f742. Criteria 1 and 2: the statistics tests of test_machine_ha.py. Criterion 3: the get_statistics tests of test_runner.py. Criterion 4: design-machine.md sections 5.2 and 20.10. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The channel gives long-term statistics in the read scope, and the runner maps ha.get_statistics to it. Channel and runner tests prove it.
<!-- SECTION:FINAL_SUMMARY:END -->
