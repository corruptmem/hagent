---
id: TASK-80.4
title: Resume a turn that the app or the budget stopped
status: Done
assignee:
  - '@builder'
created_date: '2026-11-30 23:59'
updated_date: '2026-12-01 11:26'
labels:
  - code-first
dependencies:
  - TASK-80.3
parent_task_id: TASK-80
priority: high
ordinal: 123000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Only a stop from outside the agent continues a turn: an app stop or crash (an interrupted turn) and a budget stop. The app resumes the turn from its last safe step with StepPersistence (continue_run), after the app start or when the budget is free again. A turn that fails for another reason does not resume. This is the only cross-turn continuation.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An interrupted turn resumes after the app start from the last complete snapshot of its run
- [x] #2 A budget-stopped turn resumes when the budget is free again
- [x] #3 A turn that failed for another reason does not resume
- [x] #4 Docs describe it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Wake reason resume (turn_id, cause interrupted|budget, at, attempt); merges into any turn; requeue never puts it back.
2. Waker: add resume on load() for running turns (crash), on cancel (app stop) and on a budget-held outcome; MAX_RESUMES 3 app stops in a row.
3. Runner: nothing new for the resume itself: each turn continues from the newest complete snapshot (harness continue_run), so the resumed turn starts at the last safe step of the stopped run. PlanSaver writes the plan before each model request when it changed, so a stopped turn keeps its plan.
4. Prompt text for resume; transcript kind resume (API and UI).
5. Tests, docs, changelog.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: wake reason resume {turn_id, cause interrupted|budget, at, attempt}. Added at load() for turns left running (crash), on cancel in Waker._run (app stop, the only path that cancels a turn: component.stop -> waker.close), and on a budget-held outcome. MAX_RESUMES = 3 app stops in a row; a budget stop adds no attempt. StepPersistence check: each turn already continues from the newest complete snapshot (continue_run), and the stopped run holds it, so no new resume code was needed in the runner; test_a_stopped_turn_resumes_from_its_last_safe_step proves it. PlanSaver writes the plan before each model request when it changed, so the stopped turn keeps its plan. Prompt part '### resume'; transcript kind resume (API and UI).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after three reviews (review80/findings*.md). Goal turns with a plan verifier (self-reported plan, documented); no per-turn limits; wake reasons join running turns; stopped turns resume from the last safe step with unresolved and ran HA writes listed; turning an agent or code_agents off cancels its turn. Follow-up: operator stop-turn action.
<!-- SECTION:FINAL_SUMMARY:END -->
