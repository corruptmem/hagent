---
id: TASK-224
title: Outcome records for the goal verifier and the trajectory judge
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 14:08'
updated_date: '2026-12-09 23:23'
labels:
  - code-agents
dependencies:
  - TASK-172
priority: low
ordinal: 286000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-172 finding (docs/research/2026-12-09-model-performance-data.md, follow-up 4): a small table of goal verifier verdicts and trajectory judge steers, with the turn invocation ID and the model of the turn, with retention. Then the usage block gets the verifier acceptance rate and the steers per turn.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each verifier verdict and judge steer writes a row with the turn and model (test)
- [x] #2 The usage block shows the acceptance rate and steers per turn per model (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration: new table code_goal_outcomes (invocation_id, provider, model of the turn, kind accepted/rejected/failed/steer/all_good, at), indexes on invocation_id and (model, at).
2. Per-turn recorder in the turn runner: sync add(kind), one flush db.run at turn end. GoalState._judge records accepted/rejected/failed; TrajectoryJudge.on_verdict records steer/all_good.
3. Retention: prune_turn_batch deletes the outcome rows of the deleted turns; docstring and test.
4. Usage: read the table in short steps (model seek, pages of PAGE_ROWS); block() gets model-level goal_verify (verdicts, acceptance_rate) and judge (judged_turns, steers, steers_per_turn); rates null below MIN_SAMPLES; no agent ID.
5. Tests, docs (api.md, design), changes/TASK-224.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: migration 20261209163153 (code_goal_outcomes, indexes on invocation_id and (model, at)); code/outcomes.py OutcomeRecorder (in memory, one write after the run, also on cancel); GoalState._judge records accepted/rejected/failed; TrajectoryJudge on_verdict records steer/all_good; prune_turn_batch deletes the rows with their turn; usage block gets outcomes (goal_verifier: verdicts, failed, acceptance_rate; trajectory_judge: reviews, judged_turns, steers, steers_per_turn), rates null below 20, read in short steps. Docs: api.md, design-code-first.md, changes/TASK-224.md, frontend type. Judge review still in flight at the end of a run is cancelled by the harness and records nothing.

Review (2026-12-09): both ACs met. Added a cancel-path test (1f55a490). Doc limits recorded in docs/api.md: purpose filter can hide the block; fallback-model turns; late judge reviews lost.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Goal verifier verdicts and trajectory judge reviews write code_goal_outcomes rows with the turn and its chat model; the usage block shows acceptance rate and steers per turn per model. Verified by the reviewer: 291 touched tests passed, mutation-checked cancel-path test added, mypy clean.
<!-- SECTION:FINAL_SUMMARY:END -->
