---
id: TASK-46
title: >-
  Invocations screen: activity log with summaries, filters and a side-panel
  trace
status: To Do
assignee: []
created_date: '2026-11-22 14:21'
labels:
  - feature
  - frontend
dependencies: []
priority: medium
ordinal: 49000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The invocations screen is a long flat list that is hard to read with hundreds of invocations a day and opens each trace as a separate page. Turn it into an activity log: a summary of activity over time, dense rows with the key facts, fast filters, infinite scroll, and the trace in a side panel.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 API: an invocation summary route for an agent (or all agents) and a time range, bucketed by hour or day, with counts by path (rule, agent_turn, fallback), source and status, plus cost and tokens; documented and tested
- [ ] #2 Summary header: a small stacked bar chart of invocations per bucket by path, with totals for the range (count, cost, share answered by rules, fallbacks); clicking a bucket filters the list to it
- [ ] #3 List: dense rows with time, source, path badge (rule name for rule answers), status, cost, duration and the first line of the result; filter chips for source, path, status and date range plus the existing text search; infinite scroll with the cursor API; virtualised for thousands of rows
- [ ] #4 Selecting a row opens the trace in a side panel (deep-linkable), with tool calls collapsed by default, large results lazily expanded, and provider calls summarised
- [ ] #5 Works at phone width (the panel becomes a full-screen view) and in HA light and dark themes; vitest tests cover filtering, the summary click-through, paging and the side panel
<!-- AC:END -->
