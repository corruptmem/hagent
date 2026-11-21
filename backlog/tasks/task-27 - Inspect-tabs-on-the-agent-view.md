---
id: TASK-27
title: Inspect tabs on the agent view
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:05'
updated_date: '2026-11-21 22:55'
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
- [x] #1 The agent view has tabs for invocations, rules, schedules, permissions, changes, cost and approvals, next to definition, versions and test
- [x] #2 Each inspect tab shows only the data of that agent, without an agent filter control; the other filters of the screen (for example status, source, days) stay
- [x] #3 Links inside a tab (an invocation trace, a rule, an approval) open in the agent view and keep the agent context; the back navigation returns to the tab
- [x] #4 Each tab has its own URL, so a person can link to it and reload it
- [x] #5 The approvals API accepts an agent filter (`GET api/approvals?agent_id=`); docs/api.md describes it
- [x] #6 The inspect area for all agents keeps working, and its rows link to the matching agent tab
- [x] #7 The tabs share the screen components with the inspect area; no screen is copied
- [x] #8 The tab bar works at phone width
- [x] #9 Tests cover the agent filter of each tab, the tab URLs and the approvals agent filter; tests do not need a live HA
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: add an optional agent_id filter to GET api/approvals (service and API). Add a test. Describe it in docs/api.md.
2. Front end: AgentShell gives the agent ID to its child routes through a React context (InspectAgentScope, scope.ts). The inspect screens read it. In the agent view they hide AgentSelect and use the agent ID in each query.
3. Link helpers in screens/inspect/common.tsx (InvocationLink, RuleLink, ApprovalLink, InspectListLink, AgentLink, and useOpenList). Each helper picks the agent route or the inspect route from the context.
4. Routes under /agents/$agentId: invocations, invocations/$invocationId, rules, rules/$ruleId, schedules, permissions, changes, cost, approvals, approvals/$approvalId. Tabs in AgentShell.
5. In the inspect area, the Agent cells link to the matching agent tab.
6. Tests for each tab filter, the tab URLs, the links and the approvals filter. Update frontend/README.md.
7. Tabs scrolls the active tab into view at phone width. Check it with a screenshot at 375 px. Merge impl2, run mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions:
- Agent context: AgentShell puts a React context (InspectAgentScope) around its Outlet. The screens do not read `agentId` from the URL, because `/inspect/rules/$agentId/$ruleId` also has that parameter.
- AgentSelect returns null in the agent view. useAgentFilter returns the agent of the view. Invocations merges agent_id into its query filters, so the other filters cannot clear it.
- AC #6 reading: in the inspect area, the agent name in a row links to the same tab of that agent (Invocations, Schedules, Changes, Approvals, Cost by agent). The primary row link (trace, approval) stays in the inspect area. A deleted agent and 'No agent' show only text. Rules and Permissions have no agent column, so they have no such link.
- Invocations.tsx, Trace.tsx and Cost.tsx: changes are limited to the agent filter and the links (task-30 merge). The Agent columns stay. Cost Rows takes an optional `label` node for the agent link.
- Tabs (shared component): after each navigation and each width change, the bar centres the active tab if it is out of view. Without this, the active tab of the 10-tab bar was off-screen at 375 px.

Validation:
- app/tests/test_approvals.py::test_api_filters_by_agent: the agent filter, an empty result for another agent, 400 invalid_query for bad IDs.
- frontend/src/screens/inspect/AgentTabs.test.tsx (17 tests): each of the 7 tabs requests only its agent, has no agent select and keeps its other filter; the tab URLs; trace, rule and approval links stay in the agent view; back links return to the tab; direct load of a detail URL; inspect-area agent links; the active tab scroll.
- Headless Chrome screenshots at 375 px of /agents/<id>/rules and /agents/<id>/approvals (Vite dev server, no app): the tab bar scrolls sideways and the active tab is in view. The screenshots hide scrollbars, so they do not prove the page width. The CSS rule (TableWrap, scroll-x bars) is unchanged.
- mise run check after git merge impl2: ruff, mypy, 1151 app tests, integration tests, frontend check (126 tests) pass.

Note: vite preview of the build shows a blank page on a deep URL, because the relative asset paths need the <base> element that the app adds. This is expected and outside this task.
- docs/design.md section 7.2: one paragraph about the inspect tabs on the agent view.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The agent view now has tabs for invocations, rules, schedules, permissions, changes, cost and approvals. Each tab reuses the inspect screen component, filtered to the agent through a React context. The agent filter is hidden, and the other filters stay. Links inside a tab (trace, rule, approval, back links, rule delete) stay in the agent view. Each tab and detail view has its own URL under /agents/<id>/. In the inspect area, the agent name in a row links to the same agent tab. GET api/approvals accepts agent_id (docs/api.md). The shared Tabs component scrolls the active tab into view at phone width. Verified with 17 new frontend tests, one new app test, 375 px screenshots and mise run check.
<!-- SECTION:FINAL_SUMMARY:END -->
