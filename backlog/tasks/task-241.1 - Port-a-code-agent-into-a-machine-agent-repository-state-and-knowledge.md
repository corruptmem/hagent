---
id: TASK-241.1
title: >-
  Code-agent runner for machine agents: run a code-agent repository in a machine
  without changes
status: To Do
assignee: []
created_date: '2026-12-12 00:01'
updated_date: '2026-12-12 00:16'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 346000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent has a git repository with a handle() entry function, the hagent client library (client/), agent.toml schedules and subscriptions, state/ and knowledge files. A machine agent runs its own loop and reaches HA only through the machine channel. The operator wants to move live code agents to machines while the live agents keep changing. So the repository must run in the machine without changes, and a later sync must be a pull of the repository. This task adds a generic runner for this, and a procedure for the move.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The export of a code agent (TASK-209.3) gives everything that the machine agent needs: repository with history, state, and the content of each attached knowledge store as files
- [ ] #2 The scope, inputs, outputs and schedules of the code agent map to the machine definition and its triggers; the procedure lists each field that has no machine equivalent
- [ ] #3 A test port of a sample code agent runs on the VM and publishes its outputs
- [ ] #4 The procedure is in the standalone README or design-machine.md
- [ ] #5 The runner gives the hagent client library over the machine channel: HA reads and service calls through /ha/api, outputs through /outputs; the same scope checks apply
- [ ] #6 The runner calls handle() with the typed Invocation values, from machine triggers made from the agent.toml schedules and subscriptions
- [ ] #7 A library call with no machine equivalent (for example knowledge stores) fails with a clear error code, and a test covers it
- [ ] #8 A testing switch turns each HA service call into an output value and sends nothing to HA; a test proves that no call reaches HA
- [ ] #9 Two code-agent repositories can run side by side in one machine, each with its own handle(), state and tests
<!-- AC:END -->
