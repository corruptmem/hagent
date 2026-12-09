---
id: TASK-209
title: Standalone install on a dedicated VM
status: In Progress
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 01:48'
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
- [ ] #1 All subtasks are done
- [ ] #2 The live agents run on the VM install and the app install is off
<!-- AC:END -->
