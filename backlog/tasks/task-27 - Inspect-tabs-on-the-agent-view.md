---
id: TASK-27
title: Inspect tabs on the agent view
status: To Do
assignee: []
created_date: '2026-11-21 21:05'
labels:
  - frontend
  - app
dependencies: []
references:
  - frontend/src/router.tsx
  - frontend/src/screens/inspect
  - docs/api.md
priority: medium
type: feature
ordinal: 27000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent view has three tabs: definition, versions and test. The inspect area has seven screens for all agents: invocations, rules, schedules, permissions, changes (audit), cost and approvals. To inspect one agent, a person must leave the agent view, open an inspect screen and select the agent in a filter.

This task adds the inspect screens as tabs on the agent view, filtered to that agent. The inspect area for all agents stays.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agent view has tabs for invocations, rules, schedules, permissions, changes, cost and approvals, next to definition, versions and test
- [ ] #2 Each inspect tab shows only the data of that agent, without an agent filter control; the other filters of the screen (for example status, source, days) stay
- [ ] #3 Links inside a tab (an invocation trace, a rule, an approval) open in the agent view and keep the agent context; the back navigation returns to the tab
- [ ] #4 Each tab has its own URL, so a person can link to it and reload it
- [ ] #5 The approvals API accepts an agent filter (`GET api/approvals?agent_id=`); docs/api.md describes it
- [ ] #6 The inspect area for all agents keeps working, and its rows link to the matching agent tab
- [ ] #7 The tabs share the screen components with the inspect area; no screen is copied
- [ ] #8 The tab bar works at phone width
- [ ] #9 Tests cover the agent filter of each tab, the tab URLs and the approvals agent filter; tests do not need a live HA
<!-- AC:END -->
