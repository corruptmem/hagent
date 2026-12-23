---
id: TASK-128
title: Hourly wake missed after an app restart
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 12:02'
updated_date: '2026-12-02 15:51'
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
- [x] #1 The cause is found and recorded
- [x] #2 A restart within one schedule check interval before a cron fire still gives the wake (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read check_schedules, _wake_before and the start-up order of the timers. 2. Reproduce with a fake clock that has microseconds: old process checks, new process checks 60 s after a start at 10:58:59.4. 3. Fix the next-fire search in one helper for both callers. 4. Add a debug log line for each due or not-due cron decision. 5. Tests: restart before a fire gives one wake; a check at the exact fire second counts the fire once.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause: check_schedules looked for the next fire after schedule_checked_at + 1 s. APScheduler CronTrigger.get_next_fire_time rounds its start up to a whole second (datetime_ceil). The real clock has microseconds. A check at 10:59:59.4 therefore searched from 11:00:00.4, which rounds to 11:00:01, and found 12:00. Any check in [fire - 1 s, fire) lost that fire. The 11:00 check then stamped schedule_checked_at past 11:00 and added no reason.

Why the restart hit it: _every sleeps 60 s before its first step. 0.5.25 started at 10:58:59, so the first schedule check of the new process ran at about 10:59:59.x, inside the window. Each loop then drifts by the step time, so the later checks moved out of the window (the 12:00 wakes came at 12:00:29). A restart at 14:20 puts no check near xx:59:59, so the 15:00 wake came. The window also exists without a restart; the restart only places a check in it.

_wake_before (cache expiry gate, TASK-99) used the same search. That is why the Heating cache expiry compaction started at 11:00:43: the gate saw no wake before the expiry.

Ruled out: the state lock. _check_expiry holds state.lock only to spawn the compaction task, not while the compaction runs, so it cannot block _check_schedule. wake_cron reads code_declarations from the database and does not depend on start-up order.

Fix: new helper waker.next_fire(cron, zone, after) searches from after + 1 microsecond. Cron fires fall on whole seconds, so no fire is skipped, and a check at exactly 11:00:00.000000 already counted the 11:00 fire, so no double wake. _check_schedule and _wake_before both use it. A debug log line records each due or not-due cron decision. The 24 h default wake is unchanged.

Tests (app/tests/test_code_wakes.py): test_a_restart_just_before_a_cron_fire_still_wakes_once (two Waker instances on one database, old process checks at 10:57:30.25 and 10:58:30.25, new process checks at 10:59:59.4 and 11:00:59.4: one schedule wake for 11:00, none at 11:01:59 or 11:30:59; _wake_before sees the 11:00 fire) and test_a_check_at_the_fire_second_counts_the_fire_once. Both fail without the fix and pass with it. Touched tests pass: test_code_wakes.py, test_code_cache_compaction.py, test_changelog.py (96 passed). ruff, ruff format and mypy pass on the touched files.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Cause: the schedule check searched for the next cron fire from last check + 1 s; APScheduler rounds up to a whole second, so a check in the last second before a fire (the first check 60 s after the 10:58:59 start) skipped that fire. next_fire now searches from last check + 1 µs, used by the schedule check and the cache-expiry lookup; a debug line records each decision. Tests: a restart just before a fire wakes once; a check at the fire second counts it once. Review checked DST and the 24 h default. Released in 0.5.30.
<!-- SECTION:FINAL_SUMMARY:END -->
