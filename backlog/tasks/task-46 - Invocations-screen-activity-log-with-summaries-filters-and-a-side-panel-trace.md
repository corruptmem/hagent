---
id: TASK-46
title: >-
  Invocations screen: activity log with summaries, filters and a side-panel
  trace
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 14:21'
updated_date: '2026-11-22 15:27'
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

Update: the stale-row limit is fixed. While the log shows only its first page at the top, each change event loads that page again from now, so a running row shows its end (test: 'shows the end of a running invocation without a person's action'). The list key leaves out the end time, so a live reload keeps the list element and the focus. 'Show N new invocations' scrolls to the top. Escape closes an open explanation or dialog before the panel (test added).
AC #5 evidence detail: the theme check used the HA default light and dark tokens through prefers-color-scheme (contrast tests and screenshots). It was not tested inside a live HA parent theme.
Proposals for the lead: (1) an index on invocations(created_at): the all-agents summary scans the table; it needs a migration number from the lead. (2) Take the bucket time zone from HA (get_config, as the rules component does) instead of TZ or the system offset; the Cost view has the same gap. (3) The router reads an all-digit trace ID in a hand-typed URL as a number; links from the app are not affected.

Review fixes (lead review of task-46):
- M2: the list response has now (the app time before the query). A preset list has no before; the query for new rows starts at now of the first page. Test: an app clock 10 minutes ahead shows its rows and makes no reload loop.
- L6: SQL drops leading white space before the 2000-character head (ltrim). The preview drops the end of a cut head (64 characters or the longest JSON-escaped secret) after the replacement of whole secrets. Tests: the reviewer repros and two more cases.
- L7: migration 1170_invocation_created_index.sql (index invocations_created on invocations(created_at)). Test: EXPLAIN QUERY PLAN of both summary statements uses invocations_created and no table scan. The summary key is no longer below inspect; it loads again after events at most every 10 s (timing.summaryMs). provider_calls needs no new index: the summary joins on provider_calls_invocation.
- L8: since and until must be in the years 1970 to 9000 (400); a before that overflows stays text. Test added.
- L9: closing the panel gives the focus back to the time link of the row, or else to the list box. Test added.
- L3: after a failed page the list does not load by itself; Load more tries again. Test added.
- N8: LazyDetails uses onToggle (uncontrolled details), so find in page can open it. Tests added.
- N5: json_extract replaces ->> (works without SQLite 3.38).
- N6, N7: noted here as the lead asked; no code change in this round.
- N9: a move to @tanstack/react-virtual stays for later.
Merged impl2 (TASK-42 and the workspace changes); conflicts in styles.css, help.ts and api/queries.ts were additive. mise run check passes.

Second merge of impl2 (task-43 and release 0.3.4): conflicts in inspection/api.py, inspection/component.py (reviews and time_zone options side by side) and styles.css were resolved by keeping both sides. One full check run failed once in app/tests/test_approvals.py::test_cancelled_turn_clears_and_ignores_later_accept (no notify call yet). That test does not touch task-46 code; it passed 3 times alone, and a second full mise run check passed.

Lead: independent review (review-44-46) found 0 high, 1 medium, 4 low, 5 notes; M2, L3, L6-L9, N5, N8 fixed (97e9bc9, 02d6bfc). N6 (rolling first bucket loses its pressed state) and N7 (chip counts ignore the bucket filter and other chips) left as known limits; N9 later. Lead merged into impl2 with task-44 and ran the 0.3.5 release checks.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 14:58
---
Ready for review. Proposed follow-ups: an index on invocations(created_at) for the all-agents summary (needs a migration number), the HA time zone for summary and cost buckets, and a custom search parser for all-digit trace IDs in hand-typed URLs.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Turned the invocations screen into an activity log. New summary route GET api/inspect/invocations/summary with hour or local-day buckets and counts by path, source and status, plus cost and tokens; the list gained since, result_preview and offset-safe before (docs/api.md updated). The UI shows a stacked bar chart with totals (a bar filters the list), filter chips, a date range, the history search, a virtualised list with cursor paging, and a deep-linkable trace side panel (compact trace, full screen at phone width). Verified with pytest (test_inspect.py), vitest (Invocations, AgentTabs, contrast), headless Chrome screenshots in light and dark at desktop and phone width, and mise run check.
<!-- SECTION:FINAL_SUMMARY:END -->
