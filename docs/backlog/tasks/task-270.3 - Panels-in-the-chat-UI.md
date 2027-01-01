---
id: TASK-270.3
title: Panels in the chat UI
status: Done
assignee: []
created_date: '2026-12-25 21:45'
updated_date: '2027-01-01 03:54'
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
- [x] #1 Each component of the first catalog works on a phone, in light and dark, and with the keyboard
- [x] #2 The chat shows a waiting, sent and failed state of an action
- [x] #3 An unknown component or version shows the plain text of the message
- [x] #4 The default agent has instructions for when and how to use a panel
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The chat draws the panels with the catalog of hagent: card, text, value, link, button, choice, slider and a simple chart. The renderer loads only when a chat has a panel. gpt-6-luna made a form with two choices and used the answer (0.003 USD, before the review fixes). Landed as 4c22238c. Not live. Not checked: a real phone, a screen reader.
<!-- SECTION:FINAL_SUMMARY:END -->
