---
id: TASK-210.5
title: 'Machine channel: operator UI over AG-UI and MCP Apps'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:52'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.3
  - TASK-208.3
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 265000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The machine agent writes chat messages, status and progress as AG-UI events, and receives operator messages. The operator chat of a machine agent renders the events and MCP Apps views in a sandboxed frame. Pins and notices keep working.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator chats with a machine agent and sees its status and progress live
- [ ] #2 An MCP Apps view renders in a sandboxed frame and cannot read the hagent UI (test)
- [ ] #3 The surface records the chat for Inspect, as for the other harnesses
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): no runtime change.
<!-- SECTION:NOTES:END -->
