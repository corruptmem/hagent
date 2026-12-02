---
id: TASK-128
title: Hourly wake missed after an app restart
status: In Progress
assignee: []
created_date: '2026-12-02 12:02'
updated_date: '2026-12-02 15:32'
labels:
  - code
  - wake
dependencies: []
priority: low
type: bug
ordinal: 171000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live evidence 2026-12-02: 0.5.25 started at 10:58:59. No code agent got its [wake] cron 0 * * * * turn at 11:00 (Climate Fusion, Heating (code), Occupancy (code)); pending wakes stayed empty and no error was logged. Turn starts worked (a chat turn at 11:53 started at once). The 12:00 wakes fired normally at 12:00:29. Heating had a cache expiry compaction at 11:00:43, which only runs when no wake fires before the cache expires, so the schedule check had added no reason by then. waker.py did not change in 0.5.25. Suspects: the first check after start versus schedule_checked_at written by the old process, or the agent state lock held by a cache expiry compaction during the check. Add a debug log line for each due or not-due decision of check_schedules, then reproduce with a restart shortly before a cron fire.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The cause is found and recorded
- [ ] #2 A restart within one schedule check interval before a cron fire still gives the wake (test)
<!-- AC:END -->
