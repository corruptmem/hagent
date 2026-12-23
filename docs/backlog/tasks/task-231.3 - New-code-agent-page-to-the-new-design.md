---
id: TASK-231.3
title: New code agent page to the new design
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-12 11:15'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-231
ordinal: 316000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild the New code agent page: a Code, Pipeline and Machine switch, Name and Brief, and the guide 'What makes a good brief' (purpose, scope, hard rules, success, when to ask you) beside the form. The brief is optional. The design is the board 'New agent (Code)' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The type switch moves between the three new agent pages
- [x] #2 An agent can be created without a brief; the guide shows beside the form, and below it on a phone
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. NewAgentScreen: back link to Agents, title, one description line from the harness folder, and a kind switch (links with aria-current) built from the descriptors, in the menu order.
2. NewAgentForm: a card with Name, the harness fields, Cancel and Create agent, and an optional aside beside the card (below it on a phone). Drop the newAgent intro.
3. Code harness: field 'Brief' (operator_instructions, optional) and the guide 'What makes a good brief'. Pipeline and machine keep their fields in the new frame.
4. Text in help.ts. Tests: the switch moves between the pages; create without a brief sends operator_instructions null; the guide shows.
5. CHANGELOG fragment, screenshots at 1440 and 390 px dark.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch ui-home (commit 7533161d).
- NewAgentScreen: link back to the agents, title 'New <kind> agent', one description line (newAgentIntro of the harness registration, text from help.ts), and a kind switch (nav 'Agent kind', links with aria-current) in the order of the Create agent menu: Code, Machine, Pipeline with the fixture. The board shows Code, Pipeline, Machine; one order for the menu and the switch is simpler.
- An unavailable harness stays a link in the switch; its screen shows the reason.
- NewAgentForm: a card with Name, the harness fields, Cancel and Create agent; an optional aside beside the card, below it on a phone (flex-wrap).
- Code agent: field 'Brief' (operator_instructions, optional) with the board hint and placeholder, and BriefGuide beside the form. Pipeline and machine keep their fields in the new frame; the machine page itself is TASK-210.30.
- Removed the newAgent intro: the board has none.
- Rule conflicts that follow the board: the code description line has two sentences, and the Brief hint shows on the screen, not in a toggletip.
- Verified: newAgentScreen.test.tsx (switch moves between the three pages; create without a brief sends operator_instructions null; guide beside the form), DefinitionView.test.tsx. npm run check: 711 tests pass. Screenshots at 1440 and 390 px dark show the guide beside and below the form.

2026-12-10: merged into main (27d60430); frontend check green (711 tests). Not deployed.

2026-12-12 VM check (main 1dbc1a12+): headless Chrome screenshots of /, /health, /settings and /agents/new at 1440 and 390 px dark: pages render, no horizontal overflow, no page errors.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built to the dark-mode design canvas and merged on 2026-12-10; released to the VM with each later release; checked on the VM on 2026-12-12 (pages render at 1440 and 390 px, no overflow, no page errors).
<!-- SECTION:FINAL_SUMMARY:END -->
