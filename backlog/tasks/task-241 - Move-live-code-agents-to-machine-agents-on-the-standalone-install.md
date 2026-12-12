---
id: TASK-241
title: Move live code agents to machine agents on the standalone install
status: To Do
assignee: []
created_date: '2026-12-12 00:01'
updated_date: '2026-12-12 00:13'
labels:
  - machine
  - deploy
dependencies: []
priority: high
ordinal: 345000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided to move live code agents from the HA app install to machine agents on the standalone install (the dedicated VM). The first move combines two live agents (an estimator agent and a controller agent) into one machine agent. The old agents stay disabled, not deleted, so that the operator can go back. The live HA app install must keep working until each cutover.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A documented procedure moves the repository, the learned state and the knowledge of a code agent into a machine agent
- [ ] #2 A machine agent can run beside the old agent with read scope and outputs under new keys, and a cutover gives the old entity IDs back to the new outputs
- [ ] #3 The old agent can take control again in one step after a cutover
- [ ] #4 Each harness gap that blocks a live controller has its own task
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
<!-- SECTION:NOTES:END -->
