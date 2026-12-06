---
id: TASK-182
title: 'Agent list: budget bar for each agent'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 22:17'
updated_date: '2026-12-06 22:40'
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
- [x] #1 Each agent row in the agent list shows a budget bar and the used amount against the daily budget, with the same look and colours as the bar in the chat status popover
- [x] #2 An agent with no budget, or with no data, shows a clear empty state and the list still renders
- [x] #3 The list loads the budget data for all agents with one request (a new or extended route), documented in docs/api.md, and refreshes on the same cadence as the status popover
- [x] #4 The bar is readable at phone width and in the light and dark themes
- [x] #5 Tests cover the route and the list cell; npm run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: Meter.budgets_today() gives the budget day, the installation budget and the budget of each live agent (spent, reserved, budget; the agent with its sub-agents), from one clock read. New route GET api/usage/today in UsageApi; keep GET api/agents/{id}/usage/today. Tests in test_providers_budget.py.
2. docs/api.md: new section 'Budgets of all agents today'.
3. Front end: move Bar, BudgetBar, used(), usedText(), usd(), tone() from StatusPopover into components/BudgetBar.tsx; StatusPopover imports them.
4. usage.ts: budgetsTodayQuery (same 60 s poll, key below 'inspect' so turn events refresh it).
5. AgentsList: the 'Cost today' cell shows the bar and 'used / budget'; no data or budget 0 gives an empty state. Tests in AgentsList.test.tsx.
6. Changelog fragment changes/TASK-182.md; npm run check, ruff, mypy, touched pytest.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Back end: Meter.budgets_today() and GET api/usage/today (one budget_state per live agent, so the numbers match the budget check and the popover). Front end: Bar/BudgetBar moved to components/BudgetBar.tsx, usd/tone/used to components/budget.ts (react-refresh lint rule); StatusPopover imports them. New 'Budget today' column in the agent list next to 'Cost today' (cost = own spend; budget = subtree plus reservations, so two columns). Budget 0 shows the full error bar and 'No budget'; no data shows a dash. Query key ['inspect','budgets-today'] so turn events refresh it, plus the 60 s poll. AC #4 not checked in a browser: the bar uses the same colour tokens as the popover, width 56px, no wrap.

Round 2: the phone card gives the budget cell its own line (flex, centre alignment); the desktop cell uses vertical-align: middle. The harness fake API has the route api/usage/today. An agents event refreshes the budgets. AC #4 checked with the harness at 360, 390 and 1440 px, light and dark; shots.mjs reports no overflow, no small targets and no missed taps. Screenshots: /tmp/claude-1001/-home-corruptmem-projects-hagent/71926502-42bb-4f6f-a212-9c77a89e2515/scratchpad/shots-182/agents-{360,390,1440}-{light,dark}.png
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Agent list column 'Budget today': shared BudgetBar (moved from StatusPopover), one route GET api/usage/today for all live agents, refresh with inspect events and on the agents topic, harness route and screenshots at 360/390/1440 px in both themes. Full check passed after merge.
<!-- SECTION:FINAL_SUMMARY:END -->
