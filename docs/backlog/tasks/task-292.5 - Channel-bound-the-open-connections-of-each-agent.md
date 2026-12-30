---
id: TASK-292.5
title: 'Channel: bound the open connections of each agent'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 17:46'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 477000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The channel counts requests, not connections. One agent must not use the open files of the whole app.

Source: code review of 2026-12-30, finding F6. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The channel of one agent holds at most N connections and closes the next one at once.
- [x] #2 An idle connection with no request closes after at most 75 s.
- [x] #3 A test opens 2 N idle connections for one agent, and the channel of another agent still answers.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "scope"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each channel socket takes at most 300 connections and closes an idle one after 60 s. A test opens twice the limit on one socket while another agent still gets answers. Reviewed by a model of another company. On main as f972fa5e; the full check passed (7181 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
