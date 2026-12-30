---
id: TASK-292.3
title: 'Audit table: bound the size and the count of denied calls'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 17:57'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 475000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The audit row of a denied call holds the whole request, and no rule deletes it. The table must stay bounded for each agent.

Source: code review of 2026-12-30, finding F4. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An audit row holds a bounded part of the request, with the full length and a hash.
- [x] #2 After a set count of denied calls of one agent in a day, one summary row with a count replaces more rows.
- [x] #3 A retention rule deletes old denied rows, also the rows of a deleted agent.
- [x] #4 The radio routes of the channel have a call limit in 60 s.
- [x] #5 The 'Outside a turn' view of an hour with 1,000 rows of the largest size takes less than 100 ms on the database thread.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A denied call and a read keep at most 4 KiB of the request, with length and hash; a permitted change keeps up to 256 KiB. 1,000 denied details for each agent and day, then one summary row; denied rows go after 30 days in small steps. Radio routes: 600 calls in 60 s. The view of an hour stays below 100 ms, also with changes of 256 KiB. Reviewed by a model of another company. On main as 4ba2e811; the full check passed (7209 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
