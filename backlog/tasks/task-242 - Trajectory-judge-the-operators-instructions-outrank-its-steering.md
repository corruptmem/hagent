---
id: TASK-242
title: 'Trajectory judge: the operator''s instructions outrank its steering'
status: To Do
assignee: []
created_date: '2026-12-12 04:29'
labels:
  - code
dependencies: []
priority: high
ordinal: 350000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-12 the operator asked the live Heating Agent to turn off the course-correcting judge (the harness TrajectoryJudge). The judge steered the agent to refuse: it said not to disable or bypass the judge and to tell the operator that it cannot. The judge focus (LIVE_FOCUS in code/goal.py) does not say that the operator's instructions outrank its steering, so a steer can tell the agent to disobey the operator. Since TASK-82.1 the judge is also a fixed capability with no off-switch; on the live 0.6.0 install the definition flag capabilities.trajectory_judge still exists, and the operator turned it off for the Heating Agent (version 18). Fix the principle, not this case: the judge must never steer the agent against an explicit operator instruction, and the operator must be able to turn the judge off for one agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The judge focus states that an explicit instruction of the operator in the turn or in the operator instructions outranks a steer, and that the judge never tells the agent to refuse or disobey the operator (test of the focus text)
- [ ] #2 The operator can turn the trajectory judge off for one code agent; the agent cannot change this itself (test)
- [ ] #3 A definition with capabilities.trajectory_judge false from the live 0.6.0 install keeps the judge off after an upgrade (test)
<!-- AC:END -->
