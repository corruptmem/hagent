---
id: TASK-210.27
title: Machine /trace panel
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 05:12'
labels:
  - machine
  - frontend
  - observability
dependencies:
  - TASK-210.22
  - TASK-210.18
parent_task_id: TASK-210
ordinal: 308000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /trace panel on the spans of TASK-210.18: a turn list with one search field that holds the text search, a type filter (All types, Messages, Triggers, Schedules, Errors) and a day filter; older turns load on request; a selected turn shows a span timeline and the attributes of the selected span. The design is the board 'Machine agent – /trace panel' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Search, type and day filters narrow the turn list (test)
- [x] #2 A turn shows its spans as a timeline; a span shows its attributes (test)
- [x] #3 Span text is untrusted and shows as text only (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure GET machine/turns with 10,000 turns, spans, messages and records: no filter, each type, a search with and without a match. Record EXPLAIN QUERY PLAN and the times.
2. Extend the search to what the board names (text, tool, entity, error): the tool, the request and the error of an HA call, the model and the error of a model call, the status text of a span. Bound the scan of one call, so that a search never holds the database thread for long. The cursor continues the search.
3. Panel: one search field with the text, the type and the day. Older turns load on request. The filters run in the app.
4. A selected turn shows its spans as a timeline (model call, tool call, channel, other) with the app records under their span. A selected span shows its attributes and, closed, its model messages.
5. Span text is text only: no Markdown, no links, control and direction characters visible, each value cut with Show more. The tree is flattened with no recursion.
6. The key of one trace is outside the key that each event reloads. The trace loads again only when its turn changed.
7. Tests with HTML, long text, control characters, a missing parent, a loop and a deep tree. Screenshots, docs, the fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build: the turn filters run in the app in steps of 500 turns, at most 2 seconds for each request. With 10,000 turns a text search with no match takes 200 ms; the longest database call is 12 ms. No new index is necessary. Section 18.9 of docs/design-machine.md has the table. Span text shows as text only, with visible control characters and size limits. Tests: test_machine_traces.py, machinePanels.test.tsx, traceRows.test.ts.

Review: the span search now reads the index machine_spans_search, and the span rows of errors only. New values for 10,000 turns: a text search with no match takes 112 ms, and the longest database call is 7 ms. These values replace the ones above.

Review fixes: the picked turn stays open. The UI joins the events of one second, runs one reload at a time and stops old requests; the app then stops the search. The search finds JSON-escaped text and refuses control characters. The size of a search step follows its time: 28 ms at most with 4 HA requests of 62 kB in each turn.

2026-12-11 lead: reviewed and fixed with TASK-210.26, merged (c6bee3d9), full check PASS, released on the VM. Opened with real turns at 1440 and 390 px: no console error, no sideways scroll.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /trace panel searches and filters all stored turns in the app, in small steps, and shows a turn as a timeline with the attributes of the selected step. Text of the machine shows as text only.
<!-- SECTION:FINAL_SUMMARY:END -->
