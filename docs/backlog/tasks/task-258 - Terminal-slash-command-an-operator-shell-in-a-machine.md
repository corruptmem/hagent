---
id: TASK-258
title: 'Terminal slash command: an operator shell in a machine'
status: Done
assignee: []
created_date: '2026-12-19 00:24'
updated_date: '2026-12-31 05:19'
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
- [x] #1 A new allowlist check accepts only the fixed login-shell command; a test proves it refuses any other argv, and check_exec is unchanged
- [x] #2 IncusClient has a typed method that opens an interactive exec with a PTY, resizes the window and kills the shell (signal 9) when the browser side closes
- [x] #3 A management API WebSocket route opens the terminal only for a running machine, requires a matching Origin header and caps open terminals per agent
- [x] #4 A test proves that no machine channel or agent route reaches the terminal
- [x] #5 A Terminal panel (xterm.js) is in the panel registry; /terminal opens it, it fits and resizes, works on a phone width and closes the socket on unmount
- [x] #6 docs/api.md and docs/design-machine.md describe the route and the new operator capability; a changes/ fragment exists
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. allowlist.check_terminal: only /usr/bin/bash --login; check_exec unchanged.
2. IncusClient.terminal: interactive exec with PTY (fds 0 and control), window-resize, SIGHUP then SIGKILL at the end; run_fixed shares the exec start and stream helpers.
3. terminal_api.TerminalApi: WebSocket GET /api/agents/{id}/machine/terminal; Origin required; running machine only; 2 per agent, 8 in all; audit row per terminal.
4. Frontend: TerminalPanel (xterm.js + fit add-on) in the panel registry (/terminal, /shell, /console); touch key row; socket closes on unmount.
5. Docs: api.md, design-machine 18.17, changes/TASK-258.md. Tests: fake Incus interactive exec, live test in test_machine_incus.py.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Branch terminal (worktree hagent-wt/terminal), commits afb89f69 and 47774830. Touched tests pass: test_machine_terminal.py (31, 12 parallel runs green), machineTerminal.test.tsx, machineShell.test.tsx, structure tests. Live Incus test added but not run: it needs HAGENT_INCUS_TEST=1 as root on the VM. Reviewer review-258 runs.

Review (review-258): no blocker or important finding. Fixed 3 minor findings in ea19dda5: own Origin-to-Host check, paste in 32 KiB parts, size sent on open. Merged into main (8c8c42f6). Full mise run check green: 8415 passed. Open: AC 5 phone and real browser check, and the live Incus test (HAGENT_INCUS_TEST=1, as root on the VM). Not deployed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Browser tests in the playground open the terminal, resize it, use a phone width and check that the socket closes. They found four faults, now fixed: rows below the panel, a clipped row, no scroll by swipe, and a lost tap after a swipe. Landed as 39719ee0. Not checked: the keyboard of a real phone.
<!-- SECTION:FINAL_SUMMARY:END -->
