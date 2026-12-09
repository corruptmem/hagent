---
id: TASK-224
title: Outcome records for the goal verifier and the trajectory judge
status: To Do
assignee: []
created_date: '2026-12-09 14:08'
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
- [ ] #1 Each verifier verdict and judge steer writes a row with the turn and model (test)
- [ ] #2 The usage block shows the acceptance rate and steers per turn per model (test)
<!-- AC:END -->
