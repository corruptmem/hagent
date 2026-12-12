---
id: TASK-241.1
title: 'Port a code agent into a machine agent: repository, state and knowledge'
status: To Do
assignee: []
created_date: '2026-12-12 00:01'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 346000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent has a git repository (code, state/, knowledge files) on the app host, a definition (inputs, outputs, scope, schedules) and knowledge stores. A machine agent has none of these app features: it runs its own loop, keeps its files in the machine and has no knowledge stores. The operator needs one repeatable way to carry all of this into a new machine agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The export of a code agent (TASK-209.3) gives everything that the machine agent needs: repository with history, state, and the content of each attached knowledge store as files
- [ ] #2 The scope, inputs, outputs and schedules of the code agent map to the machine definition and its triggers; the procedure lists each field that has no machine equivalent
- [ ] #3 A test port of a sample code agent runs on the VM and publishes its outputs
- [ ] #4 The procedure is in the standalone README or design-machine.md
<!-- AC:END -->
