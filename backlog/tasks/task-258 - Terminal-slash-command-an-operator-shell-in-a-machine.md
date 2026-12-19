---
id: TASK-258
title: 'Terminal slash command: an operator shell in a machine'
status: In Progress
assignee: []
created_date: '2026-12-19 00:24'
labels:
  - machine
  - frontend
dependencies: []
priority: medium
ordinal: 387000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator types /terminal in the chat of a machine agent. A panel opens with an interactive login shell (bash -l, root) inside the machine of the agent. The management UI connects to a new WebSocket route of the management API. The app runs one fixed command through a new Incus allowlist check; check_exec stays unchanged. The shell is an operator capability only: no machine channel or agent route reaches it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A new allowlist check accepts only the fixed login-shell command; a test proves it refuses any other argv, and check_exec is unchanged
- [ ] #2 IncusClient has a typed method that opens an interactive exec with a PTY, resizes the window and kills the shell (signal 9) when the browser side closes
- [ ] #3 A management API WebSocket route opens the terminal only for a running machine, requires a matching Origin header and caps open terminals per agent
- [ ] #4 A test proves that no machine channel or agent route reaches the terminal
- [ ] #5 A Terminal panel (xterm.js) is in the panel registry; /terminal opens it, it fits and resizes, works on a phone width and closes the socket on unmount
- [ ] #6 docs/api.md and docs/design-machine.md describe the route and the new operator capability; a changes/ fragment exists
<!-- AC:END -->
