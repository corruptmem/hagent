---
id: TASK-209.3
title: Standalone backup and export of agent state
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
labels:
  - deployment
  - backup
dependencies:
  - TASK-209.1
documentation:
  - docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md
parent_task_id: TASK-209
type: task
ordinal: 258000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HA backups do not hold the agent state of a standalone install. Add an app export of the agent definitions, repositories and settings that restores on a new host, and document the hypervisor backup of the VM.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An export and a restore to an empty data directory bring back each agent with its definition, repository and settings (test)
- [ ] #2 The docs name what the export holds and what it leaves out
<!-- AC:END -->
