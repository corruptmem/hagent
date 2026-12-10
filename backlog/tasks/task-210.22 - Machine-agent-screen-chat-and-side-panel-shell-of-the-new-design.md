---
id: TASK-210.22
title: 'Machine agent screen: chat and side panel shell of the new design'
status: To Do
assignee: []
created_date: '2026-12-10 02:50'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.16
parent_task_id: TASK-210
priority: high
ordinal: 303000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild the machine agent screen to the design boards 'Machine agent' and 'Machine agent – /files panel'. The chat shows operator messages, wakes (trigger, schedule) with time and cost, grouped steps and agent text. Slash commands open a docked side panel; agent text links each known /command to its panel. The header shows the agent state and a pins button ('3 pins', red when one pin is critical) that opens /pins. Question, approval and critical cards have one small header line with an icon and '· pinned', which opens /pins. The side panel is docked at the right, has a glass background, an icon and the panel name in its header, and a round close button. The design is the board 'Machine agent' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The slash command list offers files, status, trace, skills, permissions, subscriptions, outputs, brief, budget, logs, inbox and pins; each opens its panel (test)
- [ ] #2 A /command in agent text is a link that opens that panel (test)
- [ ] #3 The pins button shows the count of open pins, is red when one is critical, and opens /pins; each 'pinned' label also opens /pins (test)
- [ ] #4 Question, approval and critical cards match the design: small header line with icon and '· pinned', main text below
- [ ] #5 The screen works on a phone width: the panel covers the chat and closes with the close button
- [ ] #6 Panels with no data source yet show an empty state, not an error
<!-- AC:END -->
