---
id: TASK-78
title: Skip schedule runs of a turned-off agent instead of submitting them
status: Done
assignee:
  - '@claude'
created_date: '2026-11-30 22:01'
updated_date: '2026-12-01 07:01'
labels:
  - scheduler
dependencies: []
priority: low
ordinal: 117000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The scheduler fires the schedule items and the minimum wake-up of a turned-off agent. The router then refuses each run with agent_off, and every run shows as a refused invocation error (seen live on a disabled agent with an hourly schedule). Fix: _fire_item and _fire_wake in scheduler/component.py check agent.enabled first and record one run with a skip status (for example skipped_agent_off), without a router submit, a warning or an invocation row. Event deliveries already drop with agent_unavailable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A schedule item or minimum wake-up of a turned-off agent submits nothing to the router and records one skipped run,A test covers a schedule item and the minimum wake-up of a turned-off agent,Turning the agent back on makes the next due run fire normally
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1500: add skipped_agent_off to the CHECK of scheduler_runs.status.
2. _fire_item: check agent.enabled before the min-interval slot; drop a waiting run of the item (merge due/count) so _release ends; record one skipped_agent_off run.
3. _fire_wake: after the wake-up job moves, record skipped_agent_off instead of a submit, so the skip counts as a wake-up.
4. Tests: schedule item, waiting run, minimum wake-up, migration 1500.
5. Docs: design.md section 12, app/README.md, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented.
- scheduler/component.py: _fire_item and _fire_wake check agent.enabled. A turned-off agent gets no router submit, no warning and no invocation row. Each fire records one scheduler_runs row with status skipped_agent_off (new _skip_agent_off, info log).
- _fire_item checks before _wait_for_slot, so an off agent never gets a deferred row. A waiting run of the item is popped (due and missed_count merged), so _release ends. A timer is used up by the skip (finally block unchanged).
- _fire_wake moves _last_fallback and the job first, so the skip counts as a wake-up: one skip each interval, also after a restart (last_fallback_times reads review runs with item NULL).
- last_scheduled_run counts only submitted runs, so a skip never delays the next schedule run after the agent is on again (AC 3).
- Moved the request build of _fire_item into _schedule_request (ruff PLR0912).
- Migration 1500_scheduler_run_agent_off.sql rebuilds scheduler_runs with the new status (as 1320 did).
- Tests: test_scheduler.py test_a_schedule_of_a_turned_off_agent_is_skipped, test_a_waiting_run_of_an_agent_that_is_turned_off_goes, test_a_wake_up_of_a_turned_off_agent_is_skipped; test_migration_1500.py.
- Docs: docs/design.md section 12 (Turned-off agents), app/README.md (Minimum wake-up), hagent/CHANGELOG.md Unreleased. docs/api.md and the frontend list no run statuses (the frontend shows the status text as is).
- Checks: lint, mypy, integration tests and frontend pass. App pytest: failures in full runs came only from /dev/shm user quota (disk I/O error, Disk quota exceeded) while other builders ran; all 166 such tests pass on re-run (--lf).
- Review fixes: merged impl2 (TASK-85 took migration 1490), so the migration is now 1500_scheduler_run_agent_off.sql and its test test_migration_1500.py starts from a database at 1490 (old_agent helper). CHANGELOG keeps both Unreleased lines. eventually() in test_scheduler.py waits up to 10 s. The wake-up skip test uses a fixed clock and checks the exact due time. The _fire_wake docstring names the skip path.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. The scheduler records skipped_agent_off runs for schedule items, waiting runs, timers and minimum wake-ups of a turned-off agent (migration 1500).
<!-- SECTION:FINAL_SUMMARY:END -->
