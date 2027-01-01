---
id: TASK-270
title: Chat panels with A2UI
status: In Progress
assignee: []
created_date: '2026-12-25 21:44'
updated_date: '2027-01-01 04:30'
labels:
  - machine
  - web
dependencies: []
documentation:
  - docs/decisions/2026-12-25-show-agent-panels-in-the-chat-with-a2ui.md
priority: medium
type: feature
ordinal: 434000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents show interactive panels in chat messages: status cards, forms, choices and simple charts. Operator decision of 2026-12-25: use A2UI, and keep the app system that exists (ui ports and the MCP Apps view code) as it is for now. The ADR holds the decision.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent posts a panel in a chat message, and a person uses it on a phone
- [x] #2 An action of a person reaches the agent with the name of the person
- [x] #3 A panel of an old message still shows when the machine is off
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
AC 1 waits for the operator: a try on a phone, on the shared playground.
<!-- SECTION:NOTES:END -->
