---
id: TASK-209.4
title: Move the live agents to the VM install
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 01:50'
labels:
  - deployment
dependencies:
  - TASK-209.1
  - TASK-209.3
documentation:
  - docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md
parent_task_id: TASK-209
type: task
ordinal: 259000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run the VM install beside the app install. Move the agents one at a time: copy, start on the VM, check, then turn the agent off on the app install. Two installs never write the same HA entities at the same time.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each live agent runs on the VM and its outputs reach HA through the integration
- [ ] #2 The app install has no agent on; the operator decides when to remove it
<!-- AC:END -->
