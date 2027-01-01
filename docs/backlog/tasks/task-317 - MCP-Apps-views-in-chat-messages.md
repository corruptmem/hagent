---
id: TASK-317
title: MCP Apps views in chat messages
status: In Progress
assignee: []
created_date: '2027-01-01 01:48'
updated_date: '2027-01-01 03:12'
labels:
  - machine
  - web
dependencies: []
priority: medium
ordinal: 579000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision of 2027-01-01: bring MCP Apps back into the chat, after the A2UI panels (TASK-270). An agent shows a custom interactive view, for example a 3D graph that a person can turn. The view code and the port mode mcp exist. Since 2026-12-10 no message can carry a view. For the playground first. Nothing goes live without the operator.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A message names a view of the mcp port of its agent, and the chat shows it in the sandboxed frame, on a phone and a desktop
- [ ] #2 The code of the view reaches no data of hagent, no other agent and no address outside, and a test shows each case
- [ ] #3 A call from the view goes only to the server of the same agent, and gives the agent no new right
- [ ] #4 When the machine is off or the view is gone, the chat shows the plain text of the message and says why
- [ ] #5 A view loads only when it is in sight, and many views in one chat do not slow the page
- [ ] #6 The ADR on A2UI gets a successor that says when to use which
- [ ] #7 The skill about the surfaces of hagent tells the agent how to make one
<!-- AC:END -->
