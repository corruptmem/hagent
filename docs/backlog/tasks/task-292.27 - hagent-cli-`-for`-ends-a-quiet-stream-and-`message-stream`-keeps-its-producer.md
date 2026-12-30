---
id: TASK-292.27
title: >-
  hagent-cli: `--for` ends a quiet stream, and `message stream` keeps its
  producer
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 16:21'
labels:
  - review
  - cli
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 499000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Two stream commands do not end as their help says.

Source: code review of 2026-12-30, findings F30, F31. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 `radio stream-records --for 2` against a server that sends a comment each 0.3 s ends with 0 after 2 s.
- [ ] #2 The test of the examples keeps a `--for` value above the heartbeat for one case.
- [ ] #3 A producer that writes 160,000 characters ends with its own status; the message is final with the title, the pin and the notice.
- [ ] #4 The help of `message stream` names the limit.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "cli"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
