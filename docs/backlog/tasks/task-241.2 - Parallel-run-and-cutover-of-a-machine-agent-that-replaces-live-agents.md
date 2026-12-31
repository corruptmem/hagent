---
id: TASK-241.2
title: Parallel run and cutover of a machine agent that replaces live agents
status: Done
assignee: []
created_date: '2026-12-12 00:01'
updated_date: '2026-12-31 02:56'
labels:
  - machine
  - deploy
dependencies: []
parent_task_id: TASK-241
ordinal: 347000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The machine harness has no shadow mode (design-machine.md section 13). A replacement agent must run beside the live agents first, without writes to live entities, and then take over their entity IDs. Consumers of the old entities (alerts, groups, dashboards, other agents) must keep working after the cutover.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 During the parallel run the machine agent has HA level read and publishes only outputs under new keys
- [ ] #2 The cutover procedure gives the old entity IDs to the new outputs, disables the old agents and gives the new agent the control scope
- [ ] #3 A rollback procedure gives the entity IDs and control back to the old agents
- [ ] #4 The procedure lists how to find each consumer of the old entities before the cutover
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-25 backlog review at 6339f742. In Progress: the parallel run and the cut-over took place (notes of TASK-241.5, TASK-241.8 and TASK-261.4). Design-machine.md section 20.8 has the cut-over. It has no written step for the consumers of the old entities (criterion 4) and only one sentence about the way back (criterion 3).

2026-12-25 correction of the backlog review: the evidence for the cut-over is ADR 2026-12-18: all live agents ran as machine agents on the VM install. TASK-261.4 is only the move to an own runtime.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Overtaken. The parallel run and the cut-over took place, and ADR 2026-12-18 removed the old harnesses, so there is no way back to an old agent. The criteria for a written procedure stay unchecked: nothing needs that procedure now.
<!-- SECTION:FINAL_SUMMARY:END -->
