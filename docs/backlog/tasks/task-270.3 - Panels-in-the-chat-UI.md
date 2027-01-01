---
id: TASK-270.3
title: Panels in the chat UI
status: In Progress
assignee: []
created_date: '2026-12-25 21:45'
updated_date: '2027-01-01 01:48'
labels:
  - web
dependencies:
  - TASK-270.2
documentation:
  - docs/decisions/2026-12-25-show-agent-panels-in-the-chat-with-a2ui.md
parent_task_id: TASK-270
priority: medium
type: feature
ordinal: 437000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The chat draws the panels of messages with the first catalog: text, values, buttons, choices, sliders and a simple chart.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each component of the first catalog works on a phone, in light and dark, and with the keyboard
- [ ] #2 The chat shows a waiting, sent and failed state of an action
- [ ] #3 An unknown component or version shows the plain text of the message
- [ ] #4 The default agent has instructions for when and how to use a panel
<!-- AC:END -->
