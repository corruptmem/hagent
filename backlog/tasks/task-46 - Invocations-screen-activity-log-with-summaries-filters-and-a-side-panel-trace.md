---
id: TASK-46
title: >-
  Invocations screen: activity log with summaries, filters and a side-panel
  trace
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 14:21'
updated_date: '2026-11-22 14:49'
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
- [x] #1 API: an invocation summary route for an agent (or all agents) and a time range, bucketed by hour or day, with counts by path (rule, agent_turn, fallback), source and status, plus cost and tokens; documented and tested
- [x] #2 Summary header: a small stacked bar chart of invocations per bucket by path, with totals for the range (count, cost, share answered by rules, fallbacks); clicking a bucket filters the list to it
- [x] #3 List: dense rows with time, source, path badge (rule name for rule answers), status, cost, duration and the first line of the result; filter chips for source, path, status and date range plus the existing text search; infinite scroll with the cursor API; virtualised for thousands of rows
- [x] #4 Selecting a row opens the trace in a side panel (deep-linkable), with tool calls collapsed by default, large results lazily expanded, and provider calls summarised
- [x] #5 Works at phone width (the panel becomes a full-screen view) and in HA light and dark themes; vitest tests cover filtering, the summary click-through, paging and the side panel
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Backend: add GET api/inspect/invocations/summary (agent_id, since, until, bucket=hour|day, dry_run). Group by UTC minute in SQL, map each minute to a bucket in the local time zone of the app in Python. Return totals and every bucket (also empty ones) with count, by_path (rule, agent_turn, fallback, none), by_source, by_status, cost_usd and token sums.
2. Backend: add 'since' to the invocation list (date range) and 'result_preview' (first line of the result, or of the error) to each list item. Tests with the fake DB; docs/api.md.
3. Frontend: summary header (stacked bars by path per bucket as buttons, totals: count, cost, rule share, fallbacks). A click on a bar adds a bucket filter.
4. Frontend: activity list with useInfiniteQuery (cursor 'before'), filter chips (source, path, status), range presets and custom dates, text search. Fixed-height rows with own windowing (no new dependency) in a scroll container; load more near the end and a Load more button.
5. Frontend: side panel trace via ?trace=<id> search param on both invocations routes; full screen at phone width. Trace: tool calls collapsed, lazy details for large JSON, provider calls summarised with the full table behind a disclosure.
6. Help text, README screens table, vitest tests with 5000-row fakes, mise run check, merge impl2.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Backend: GET api/inspect/invocations/summary (agent_id, since, until, bucket hour|day, dry_run). SQL groups by UTC minute; Python maps each minute to a bucket in the local zone of the app (TZ, else the system offset). Each bucket and the total count by path (rule, agent_turn, fallback, none), source and status, with cost and token sums. The list gained 'since' (date range), 'result_preview' (first line of the result or error, 160 characters, secrets and approval IDs replaced before the cut), and 'before' with any offset becomes UTC. No migration. Tests: app/tests/test_inspect.py (filters, previews, summary buckets, Europe/London clock change day, Asia/Kolkata half-hour hours, validation, secrets).
Frontend: Invocations is an activity log. Summary header with stacked bars by path (buttons; a press filters the list to the bucket), totals (count, cost, rule share of finished invocations, fallbacks). Filter chips for source (from the summary), path and result, a range select (24 h, 7 days, 30 days, custom dates), the history search. Rows: time link, agent link, source, path badge (rule name from the rule routes), result, duration, cost, optional tokens, result preview. VirtualList renders only the rows in view; pages load near the end and with Load more. No new dependency.
Decision: the log query key (invocation-log) is not below 'inspect', so a change event does not reload every loaded page. The list keeps a fixed end time. New rows show at once while only the first page is loaded and the list is at the top; else a 'Show N new invocations' button. A row that was running when loaded keeps its status until the list reloads.
Side panel: ?trace=<id> on both invocations routes (deep link, Escape and Close). Trace with compact: tool calls, large results, model messages and provider call tables open on request (LazyDetails). At 720 px or less the panel fills the screen and the list hides. The full trace page is unchanged.
Evidence: vitest src/screens/inspect/Invocations.test.tsx (11 tests, one with 5000 rows: at most 30 rows in the DOM, 51 page calls, a change event loads no page again), AgentTabs tests updated; contrast test adds the chart bar colours (3:1 on card, light and dark). Headless Chrome screenshots of a local Vite preview with fake data at 1400 px and 390 px, light and dark, checked by eye. mise run check passes.
Known limit: the default search parser of TanStack Router reads an all-digit trace ID in a hand-typed URL as a number; links that the app makes quote it.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Turned the invocations screen into an activity log. New summary route GET api/inspect/invocations/summary with hour or local-day buckets and counts by path, source and status, plus cost and tokens; the list gained since, result_preview and offset-safe before (docs/api.md updated). The UI shows a stacked bar chart with totals (a bar filters the list), filter chips, a date range, the history search, a virtualised list with cursor paging, and a deep-linkable trace side panel (compact trace, full screen at phone width). Verified with pytest (test_inspect.py), vitest (Invocations, AgentTabs, contrast), headless Chrome screenshots in light and dark at desktop and phone width, and mise run check.
<!-- SECTION:FINAL_SUMMARY:END -->
