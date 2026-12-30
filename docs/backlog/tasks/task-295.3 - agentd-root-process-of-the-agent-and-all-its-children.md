---
id: TASK-295.3
title: 'agentd: root process of the agent and all its children'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 17:42'
labels:
  - default-template
dependencies:
  - TASK-295.2
parent_task_id: TASK-295
priority: high
type: feature
ordinal: 544000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
systemd starts `agentd`. It knows nothing of hagent or of models. It starts the default `agent-cli` and takes care of all processes below it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 agentd starts the main session, starts it again after an end with a growing wait, and passes stop signals on, so that the machine stops in order and in time
- [ ] #2 It adopts and reaps each process that lost its parent, also the tmux server; sub-agents go on when the main `agent-cli` starts again
- [ ] #3 It starts an `agent-cli` that no longer responds again; a long model call or a long tool call is no such case; no child inherits the signal
- [ ] #4 It reports the processes below it with memory, CPU and exit codes in the journal
- [ ] #5 When the agent program cannot start, the operator reads the cause in the chat (this is TASK-293.19)
- [ ] #6 agentd uses less than 40 MB and imports no model library
<!-- AC:END -->
