---
id: TASK-241
title: Move live code agents to machine agents on the standalone install
status: Done
assignee: []
created_date: '2026-12-12 00:01'
updated_date: '2026-12-31 02:56'
labels:
  - machine
  - deploy
dependencies: []
priority: high
ordinal: 345000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided to move live code agents from the HA app install to machine agents on the standalone install (the dedicated VM). The first move combines two live agents (an estimator agent and a controller agent) into one machine agent. The old agents stay disabled, not deleted, so that the operator can go back.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A machine agent can run beside the old agent with read scope and outputs under new keys, and a cutover gives the old entity IDs back to the new outputs
- [ ] #2 The old agent can take control again in one step after a cutover
- [ ] #3 Each harness gap that blocks a live controller has its own task
- [x] #4 A documented procedure moves the repository and the learned state of an agent into a machine agent
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator decisions 2026-12-12:
- The lead ports the code from the dev side until one machine agent copies the current behaviour of the two live agents. Two sets of models in one agent are acceptable at this step.
- The live agents keep running unchanged during the port. The port starts from a snapshot export and syncs with the newest live version before the cutover.
- Testing mode before the cutover: HA level read, outputs under new keys, and the values that the controller would write go to outputs. Comparison with the live agents is local.
- The cutover happens when the operator is satisfied that the behaviour is identical. A unified model and a new planner come only after the cutover.
- The machine egress allowlist is set by the operator path (management API), not by an agent.
- Blocker for the cutover: TASK-210.43.

2026-12-25 backlog review at 6339f742. In Progress, because the subtasks have finished work. Criterion 4: design-machine.md section 20.8 gives the procedure, with the repository, state/ and the cut-over. Criteria 1 to 3 stay open for the lead.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Overtaken. All live agents run as machine agents on the VM (ADR 2026-12-18). Criteria 1 to 3 describe a way back to harnesses that no longer exist, so they stay unchecked.
<!-- SECTION:FINAL_SUMMARY:END -->
