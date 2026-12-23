---
id: TASK-170
title: Plan store that archives finished plan steps
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 02:51'
updated_date: '2026-12-06 13:02'
labels:
  - code-agents
  - cost
dependencies: []
priority: high
ordinal: 213000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code agents keep the harness Planning plan in .hagent/plan.json across turns. Finished steps never leave it, so each plan reminder (76 in 69 turns, median 7,900 characters) and each plan tool result (update_task_status(es) median 6,300-6,700 characters, because the harness returns the whole plan) carries dozens of completed steps. Measured cost about 11.60 USD over 29 Nov-6 Dec. The harness has no prune option, but Planning takes a custom PlanStore (store/store_resolver). The operator approved a plan store with an archive.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A hagent PlanStore moves completed and cancelled steps to an archive file (for example .hagent/plan-archive.jsonl, with the time and turn) at the start of each turn, or when the count of finished steps passes a small limit; the model sees open steps plus one line with the count of archived steps.
- [x] #2 Plan tool results and the plan reminder are short: status changes return a one-line acknowledgement or only the open steps (use the harness options such as inject where they fit; own code only where the harness has no option).
- [x] #3 The goal verifier, the goal stall count (plan step progress), wait_for_milestone and the /plan view (TASK-166) still work; the /plan view can show the archived steps on request.
- [x] #4 Measured on a test plan of 40 finished and 5 open steps, the reminder and a status update result are each under 1,500 characters; tests cover archive, restore of an open step, and cache stability (no history rewrite).
- [x] #5 docs/design.md, docs/api.md and the help texts match; a changelog fragment exists.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. brain.py: PLAN_ARCHIVE_FILE .hagent/plan-archive.jsonl, append and read helpers (O_APPEND, O_NOFOLLOW).
2. code/plan_archive.py: ArchivePlanStore(InMemoryPlanStore). archive(at, turn) moves completed and cancelled steps to a pending list at the start of a turn. save(tree) appends new records first (skip ids already archived), then writes plan.json. No mid-turn archive: milestone_progress needs the completed steps of the turn.
3. conversation.py: the turn path loads the plan with archive; compaction path does not. PlanSaver and _save_plan use the store save. The turn prompt gets one line with the count of archived plan steps (cache safe: new user text, no fake plan item).
4. Planning guidance: own constant on the archive; PLANNING_GUIDANCE no longer says to pass finished steps.
5. transcript plan route: progress.archived count; ?archived=1 returns archived steps with at and turn. Frontend /plan: count and a button to show archived steps.
6. Tests: archive, restore (step reopened in the turn stays; write_plan with an archived id brings it back), crash idempotence, cache stability (history prefix unchanged), route. Measure reminder and update_task_status result on 40 finished + 5 open, before and after, with the harness code.
7. Docs (design.md, api.md, help.ts), changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented ArchivePlanStore (code/plan_archive.py), archive at turn start only, restore entries for write_plan with an archived ID, count line in the turn prompt, PLAN_ARCHIVE_GUIDANCE, plan route archived=1 and progress.archived, /plan view archive list. Measured 40 finished + 5 open: reminder 4,268 -> 450 chars, update_task_status result 4,420 -> 602 chars. Tests: test_code_plan_archive.py (archive, stop between writes, restore, goal progress, sizes, no history rewrite), plan route test, Plan.test.tsx.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Plan store archives finished steps at turn start to .hagent/plan-archive.jsonl, keyed by ID and content; reminder 4,268 to 450 chars, status result 4,420 to 602 on 40+5 steps; /plan shows archived steps. Follow-up TASK-177.
<!-- SECTION:FINAL_SUMMARY:END -->
