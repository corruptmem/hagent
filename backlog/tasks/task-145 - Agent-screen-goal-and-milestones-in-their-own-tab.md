---
id: TASK-145
title: 'Agent screen: goal and milestones in their own tab'
status: To Do
assignee: []
created_date: '2026-12-04 12:45'
labels:
  - frontend
dependencies: []
priority: medium
ordinal: 188000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants the goal, its criteria and the milestones of a code agent in a separate tab of the agent screen, not mixed into the current view. Move the existing goal and milestone display to a new tab; keep the data and API unchanged.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agent screen of a code agent has a Goal tab with the goal, criteria, status, claim and milestones
- [ ] #2 The goal and milestone display no longer appears in the previous place; a short status line or link there may remain if it helps
- [ ] #3 Agents without a goal show an empty state in the tab; pipeline agents do not get the tab
- [ ] #4 The tab works on a phone-width screen and follows frontend/README.md; npm run check passes for touched tests
<!-- AC:END -->
