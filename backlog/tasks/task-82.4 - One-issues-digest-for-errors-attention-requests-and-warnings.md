---
id: TASK-82.4
title: 'One issues digest for errors, attention requests and warnings'
status: In Progress
assignee: []
created_date: '2026-12-01 00:31'
updated_date: '2026-12-02 17:03'
labels:
  - code-first
  - settings
dependencies: []
parent_task_id: TASK-82
ordinal: 126000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-01: queue errors, invalid results, attention requests and warnings of the agent's code, and deliver them together as one message in one turn, instead of separate wake reasons with separate limits. Merge identical items by fingerprint (errors, warnings) or text (attention) with counts, first and last time and one example. Pacing replaces error_interval_minutes, error_turns_per_day, fix_attempts, fix_quiet_hours, attention_interval_minutes and attention_turns_per_day (D16-D21), with fixed internal values: at most one issues turn every 10 minutes; a fingerprint that the agent already saw and that fails again waits a gentle backoff (x1.5 per repeat, from 10 minutes, cap 2 hours); a new fingerprint goes into the next issues turn; a fingerprint quiet for 24 hours after a fix resets. Warnings: capture warnings that the code logs (logging and warnings modules) per invocation, merged the same way; they ride along with any turn and start an issues turn of their own at most once a day. After three issues turns that did not fix a fingerprint, raise one HA repair issue (notification only, no stop).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Errors, invalid results, attention requests and warnings that arrive together reach the agent as one message in one turn, merged with counts
- [ ] #2 Issues turns keep at least 10 minutes apart, and a repeated fingerprint follows the x1.5 backoff capped at 2 hours; a test with a fake clock covers it
- [ ] #3 A new fingerprint is in the next issues turn regardless of the backoff of others
- [ ] #4 Warnings logged by the code are captured, merged and shown; a warnings-only issues turn starts at most once a day
- [ ] #5 After three issues turns without a fix of one fingerprint, the app raises one HA repair issue and keeps going
- [ ] #6 The removed turn settings D16-D21 load from old definitions and are ignored
<!-- AC:END -->
