---
id: TASK-209
title: Standalone install on a dedicated VM
status: Done
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:39'
labels:
  - deployment
  - integration
dependencies: []
documentation:
  - docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md
priority: high
type: feature
ordinal: 255000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run the whole app as a standalone install on a dedicated Linux VM next to HA (ADR docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md). The HA app install stays supported for the code and pipeline harnesses. The operator creates the VM on the hypervisor.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 All subtasks are done
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-09: the move of the live agents (was TASK-209.4) waits for the operator's word; it is no longer part of this task.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Standalone install on a dedicated VM: 209.1 (install, done), 209.3 (export and restore, done); 209.2 (panel proxy) dropped by the operator, 209.4 (move of the live agents) removed until the operator says.
<!-- SECTION:FINAL_SUMMARY:END -->
