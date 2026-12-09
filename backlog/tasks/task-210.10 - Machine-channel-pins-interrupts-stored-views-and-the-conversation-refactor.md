---
id: TASK-210.10
title: 'Machine channel: pins, interrupts, stored views and the conversation refactor'
status: To Do
assignee: []
created_date: '2026-12-09 10:24'
updated_date: '2026-12-09 10:51'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.5
parent_task_id: TASK-210
type: feature
ordinal: 283000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up of TASK-210.5. TASK-210.5 delivered chat over AG-UI, agent-started runs (/ui/events), MCP Apps views in a double frame on a sandbox origin per agent, and the Origin check of the management API. This task finishes the operator surface of machine agents (docs/design-machine.md sections 5.7, 9 and 9.1) and moves the conversation delivery behind the harness interface (docs/design.md 6.3). The 208.1 review found that the scheduler, the chat API and the link still reach code-harness internals for the conversation feature.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The channel path /ui/pins works (it gives 501 with TASK-210.10 now). Pins of a machine agent show in the chat and the pins screen, as for the other harnesses
- [ ] #2 An AG-UI interrupt (RUN_FINISHED outcome interrupt) shows as a pin. The operator answer resumes the run with RunAgentInput.resume (test)
- [ ] #3 The app stores the HTML of an MCP Apps view with the run record. A view of an old run shows when the mcp port is gone (test)
- [ ] #4 The view policy adds the domains that a view declares (_meta.ui.csp), within a limit (test)
- [ ] #5 A chat message to a busy machine (machine_busy) waits and retries with a backoff instead of failing at once (test)
- [ ] #6 The scheduler, the chat API and the link reach the conversation feature only through the harness interface. test_harness_reach covers it
- [ ] #7 Settings has a 'check again' action for the availability check of a harness
- [ ] #8 A machine agent has its own tabs below the Code tab (for example ports and machine state). Today the Code tab of a machine agent opens the definition view, because the machine descriptor has no tabs
<!-- AC:END -->
