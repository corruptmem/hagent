---
id: TASK-318
title: 'Chat panels: live Home Assistant values, history graphs and charts'
status: In Progress
assignee: []
created_date: '2027-01-01 01:51'
updated_date: '2027-01-01 03:12'
labels:
  - machine
  - web
dependencies: []
priority: medium
ordinal: 580000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision of 2027-01-01. New components in the A2UI catalog of hagent, after TASK-270.3. The agent names an entity, and the chat shows its state or a small history graph that stays current. The agent sends numbers, and hagent draws the chart in its own style.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A component shows the live state of an entity with its friendly name and unit, and another one its history for a period
- [ ] #2 A component shows only entities that the agent can read now, and only to a person who can see the chat. When the right ends, the value goes. A test proves it
- [ ] #3 A line, bar and area chart from numbers shows values under the pointer and to a touch, in light and dark, and has a text for a screen reader
- [ ] #4 Many live values in one chat make one shared subscription, and nothing loads out of sight
- [ ] #5 The skill of the agent tells when to use them
<!-- AC:END -->
