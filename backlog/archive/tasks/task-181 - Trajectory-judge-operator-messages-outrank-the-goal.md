---
id: TASK-181
title: 'Trajectory judge: operator messages outrank the goal'
status: To Do
assignee: []
created_date: '2026-12-06 18:39'
updated_date: '2026-12-09 02:12'
labels:
  - bug
  - waiting-operator
dependencies: []
type: bug
ordinal: 224000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The trajectory judge (purpose code_judge, judge_focus in code/goal.py) gets the open goal and is told to steer when the work drifts from the goal or the milestones. Nothing tells it that the operator's chat messages are the highest authority, or that the operator can change the goal, scope or constraints. In a live turn the operator asked a code agent to replace its goal and drop some constraints. The judge steered the agent to treat the request as a proposal only and to keep the old goal, and it stated an assumption (a read-only HA tool boundary) that neither the operator nor the goal gave.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The judge focus states that operator messages are the highest authority; work that follows an operator change of goal, scope or constraints is not drift
- [ ] #2 When the operator changes the goal, the judge expects the agent to record it (set_goal) and update the plan, and judges against the new goal
- [ ] #3 The judge still steers on safety: an HA write or a commit that the operator did not ask for, or a commit without a test and a hagent invoke run
- [ ] #4 The trajectory the judge sees marks operator messages so that the judge can tell them from agent text (verify and fix if needed)
- [ ] #5 Tests cover the judge focus with and without a goal, and the operator-precedence text; the rule stays general (no incident-specific wording)
- [ ] #6 Changelog fragment
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-09: on hold by operator request ("add it as a backlog task but don't do it right now").

2026-12-09: cancelled by the operator. Archived.
<!-- SECTION:NOTES:END -->
