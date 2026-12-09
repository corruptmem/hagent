---
id: TASK-210.5
title: 'Machine channel: operator UI over AG-UI and MCP Apps'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 05:54'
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

Spec TASK-210.2 (docs/design-machine.md, sections 5.7, 7, 9, 12): AG-UI 1.0 inbound: the app POSTs RunAgentInput to the agent's 'agui' port (forwardedProps.hagent carries source, invocation_id, result_schema); /ui/events for runs the agent starts; pins on /ui/pins; interrupts shown as pins and answered with resume. MCP Apps 2026-01-26 (not A2UI): views only on the sandbox origin (second listener) with CSP sandbox and no allow-same-origin; double-frame proxy; view tools/call forwarded to the 'mcp' port. Management API: refuse foreign Origin, require Origin or X-Hagent-UI on writes. Check how Pydantic AI 2.80 puts MCP Apps results into ACTIVITY_SNAPSHOT.

Moved from TASK-210.3: the result path value 'machine' (needs the invocations.path CHECK table rebuild migration), Feature.CONVERSATION and the conversation refactor, the Settings action 'check again' for the availability check.
<!-- SECTION:NOTES:END -->
