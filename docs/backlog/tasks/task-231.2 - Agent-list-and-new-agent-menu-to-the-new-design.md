---
id: TASK-231.2
title: Agent list and new agent menu to the new design
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-12 11:15'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-231
ordinal: 315000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild the agent list to the boards 'Home' and 'Home – new agent dropdown open': a 'Create agent' menu with New code agent, New machine agent and New pipeline agent. A harness that is not available shows its error in the menu item and cannot be chosen. The empty state invites the first agent. The design is the board 'Home' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The menu lists each harness; an unavailable harness shows its reason and is disabled (test)
- [x] #2 The empty state shows with no agents
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. NewAgentButton: main part 'Create agent' opens the default harness (lowest new_agent_order, available). The menu lists every harness: the default first with a 'Default' chip, then the others in new_agent_order. An unavailable harness shows its reason and is disabled.
2. AgentsList: count pill beside the title; a new empty state (icon, title, one sentence, 'Create your first agent'). Drop the Agents intro (the board replaces it). Keep the table, chips, pins and delete dialog.
3. Text in help.ts. Update frontend/README.md (split button).
4. Tests: menu order, Default chip, disabled item with reason, empty state. Update fakeHarness and machine tests.
5. CHANGELOG fragment, screenshots at 1440 and 390 px dark.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch ui-home (commit 7ced5c8a).
- The button is 'Create agent'. Its menu lists every harness: the default (the harness of the main part) first with the mark 'Default', then the others in new_agent_order (newAgentMenu). An unavailable harness shows its reason and is disabled. The toggle and the menu are named 'Agent kinds'.
- The count pill beside the title counts all agents, sub-agents included. PageHeader has a new count slot outside the h1.
- New empty state: icon, 'No agents yet', one sentence, 'Create your first agent' (opens the default harness; disabled with no available harness).
- Removed the Agents intro: the board has none.
- Kept from before (the board shows no list with agents): the table columns, chips, pins, copy, bin icon and the delete dialog.
- Harness: ?empty=1 gives an empty agents list; shots.mjs has the screens agents-menu, agents-empty and the new agent screens.
- Verified: AgentsList.test.tsx (count, empty state), fakeHarness.test.tsx and machine.test.tsx (order, Default mark, disabled item with reason). npm run check: 711 tests pass. Screenshots at 1440 and 390 px dark; phone audit clean.

2026-12-10: merged into main (27d60430); frontend check green (711 tests). Not deployed.

2026-12-12 VM check (main 1dbc1a12+): headless Chrome screenshots of /, /health, /settings and /agents/new at 1440 and 390 px dark: pages render, no horizontal overflow, no page errors.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built to the dark-mode design canvas and merged on 2026-12-10; released to the VM with each later release; checked on the VM on 2026-12-12 (pages render at 1440 and 390 px, no overflow, no page errors).
<!-- SECTION:FINAL_SUMMARY:END -->
