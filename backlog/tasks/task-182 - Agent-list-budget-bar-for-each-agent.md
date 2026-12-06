---
id: TASK-182
title: 'Agent list: budget bar for each agent'
status: To Do
assignee: []
created_date: '2026-12-06 22:17'
labels:
  - frontend
  - ui
dependencies: []
ordinal: 225000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent list shows, for each agent, the spend today against the daily budget of the agent, as the same small bar that the chat status popover shows (StatusPopover BudgetBar: spent part solid, reserved part lighter). The operator then sees which agents are near or over their budget without opening each agent. The list must stay fast: do not make one request per agent if one request can serve the whole list.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each agent row in the agent list shows a budget bar and the used amount against the daily budget, with the same look and colours as the bar in the chat status popover
- [ ] #2 An agent with no budget, or with no data, shows a clear empty state and the list still renders
- [ ] #3 The list loads the budget data for all agents with one request (a new or extended route), documented in docs/api.md, and refreshes on the same cadence as the status popover
- [ ] #4 The bar is readable at phone width and in the light and dark themes
- [ ] #5 Tests cover the route and the list cell; npm run check passes
<!-- AC:END -->
