---
id: TASK-241
title: Move live code agents to machine agents on the standalone install
status: To Do
assignee: []
created_date: '2026-12-12 00:01'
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
