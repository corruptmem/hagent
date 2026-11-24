---
id: TASK-56
title: >-
  Management UI: real-browser review and redesign of chat, look, navigation and
  data views
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 15:50'
updated_date: '2026-11-24 16:56'
labels:
  - feature
  - frontend
dependencies: []
references:
  - backlog/tasks TASK-25
  - TASK-44
priority: high
type: feature
ordinal: 65000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The user finds the management UI poor in four ways: the chat feels broken, the look is unpolished, navigation is hard, and data views (tables, invocations, costs, pipeline) are hard to read. TASK-25 (visual redesign) and TASK-44 (chat UX) were built against jsdom tests only. Nobody checked the UI in a real browser (TASK-25 AC #7 is still open).

Review every screen in a real browser with realistic data, find the concrete problems, and fix them. The goal is a UI that feels like a part of Home Assistant: clear navigation, a chat that behaves like a normal chat app, and data views that a person can read at a glance. Screenshots before and after are the evidence.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A local instance with realistic seed data (several agents, long chat histories with tool calls, many invocations, rules, pipeline versions, knowledge files) is captured with Playwright at phone and desktop width in light and dark mode, for every screen; the task notes list the concrete problems found per screen
- [ ] #2 Chat: behaves like a conventional chat app in a real browser (scroll, pinning to the newest message, composer, readable tool calls and system rows, no layout jumps or overflow); screenshots show it with a long history
- [ ] #3 Look: consistent spacing, typography, colour and components across all screens, matching the HA frontend; screenshots before and after for each screen
- [ ] #4 Navigation: a clear top-level structure; every screen is reachable in at most two steps from the agent list, and the current location is always visible
- [ ] #5 Data views: invocations, costs, rules, pipeline and knowledge views are readable at a glance (sensible columns, units, truncation with full value on demand, empty and error states)
- [ ] #6 Existing frontend tests pass, new tests cover the changed behaviour, and mise run check and the smoke test pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Seed a local instance (real app, FakeHA, fake OpenRouter on localhost) through the management API: several agents, 300+ chat turns with tool calls, rules in each state, pipeline versions, knowledge stores, failed, budget and approval turns. Spread the timestamps over 14 days in the scratch copy of the database.
2. Capture every screen with Playwright at 390 px and 1440 px, light and dark. Record the problems per screen in the notes.
3. Chat: full-height layout, compact header, intro and actions out of the way, quieter bubbles (time on demand, tool calls before the reply), compact system rows. Playwright behaviour check (pinning, paging, jump to latest, composer in view, layout shift).
4. Navigation: group the agent tabs into a few sections, Chat first; location always visible; every screen at most two steps from the agent list.
5. Look: shared spacing, type and number formatting; fix phone overflow (workspace, store, agent list).
6. Data views: number formatting (thousands, right aligned, tabular figures, cost precision), cost summary tiles, readable invocation rows, trace header, labels for raw identifiers, empty and error states.
7. Re-capture after each round. Merge impl2 often. vitest for changed behaviour, help text for new controls, mise run check, mise run smoke-app.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Seed (scratch folder task56, not in the repo): the real app runs locally against FakeHA and a fake OpenRouter on 127.0.0.1. seed.py drives the management API: 6 agents (one built-in, one off, one with a tiny budget), 330 chat turns with real tool calls, rules in each state (draft, shadow, active, off), 14 pipeline versions, one manual epoch, events answered by a rule, a review, two knowledge stores (one empty) with 33 files and one document. shift.py spreads the timestamps of the scratch database over 14 days.

Problems found in the first capture (29 screens x 390/1440 px x light/dark, folder task56/before):
- All agent screens: 13 flat tabs. At 1440 px the last tab is cut; at 390 px the current tab scrolls out of view. Definition (a long form) is the first tab, Chat is the fifth. The Inspect area repeats the same tabs. The location inside the agent is not always visible.
- Every screen: a long intro paragraph is always open above the content.
- Chat: the intro, the review and compaction buttons and their help text take 390 px at 1440 px and about 600 px at 390 px before the first message. The chat is a card with its own scroll box inside a scrolling page, so on a phone the composer is off screen. Each bubble shows a full date and time. Each agent bubble starts with a status chip, a cost and a Trace link. Tool calls show under the reply, not before it. System rows repeat the source ('event · rule', then 'Rule') and use tall rows. The composer help text is always visible.
- Agents list: a plain table with name, toggle, version and a long date; Copy and Delete on every row; at 390 px the table scrolls sideways and cuts the buttons.
- Invocations: each row is a flow of chips, not columns; raw identifiers (agent_turn); costs round to $0.01 or $0.
- Trace: the title uses raw identifiers; 'Ask the admin agent' shows twice; raw input JSON comes first; the provider call table wraps the cost formulas into 6-line cells.
- Cost: six tables with the same nine columns; numbers without thousands separators, left-aligned; raw identifiers (agent_turn, tool_summary); no summary figures.
- Pipeline: version reasons show 32-character rule IDs, not rule names; numeric columns left-aligned.
- Workspace (390 px): 226 px horizontal page overflow. Store view (390 px): 294-360 px overflow; the store settings form comes before the files.
- Lights chat: after an app restart the approval card shows 'cancelled' with the raw reason app_stopped.

Changes (round 1 to 4, commits on task-56):
- Navigation: the agent view has a location line (Agents › agent › tab) and one tab bar with four labelled groups: Talk (Chat, Workspace), Activity (Invocations, Approvals, Changes to HA, Cost), Automation (Pipeline, Rules, Schedules), Setup (Definition, Versions, Permissions, Test). All 13 tabs fit at 1440 px. Every agent screen is two steps from the agent list. The agent name in the list opens the chat. The store view has a location line too. At phone width the top bar is one row (the Refresh button shows its icon only).
- Introductions show two lines and a More button (one line on the chat tab, hidden on the chat tab at phone width).
- Chat: the review and compaction buttons sit in the introduction row; their help is a description and a title. The chat panel fills the window: at 390 px the composer bottom is at 827 of 844 px, with no page scroll. Bubbles show tool calls first, then the reply, then a footer with clock time, cost, Trace and a status chip only when the turn did not end with Done. Day lines are own virtual rows. System rows are one 28 px line with a source word (Event, Review, Automation) and the start of the request or the result. The list follows a last row that grows. Failure reasons get words (app_stopped: the app stopped during the turn).
- Agent list: a Cost today column (from GET api/inspect/cost?days=1, no API change), relative change times, small Copy and Delete buttons, and a card layout at phone width.
- Invocations: fixed column widths, numbers right-aligned, words for paths (Agent turn, Rule: <name>), tokens in short form.
- Trace: a header with the agent and the source, and tiles for status, path, start, duration, cost and definition version. Token cells use thousands separators and a one-line formula.
- Cost: tiles (total, mean per day, calls, input tokens with the cache share, output tokens), a day bar chart, tables with a share bar, thousands separators and right-aligned numbers, words for paths and purposes, columns with only zeros hidden, the day-and-agent table closed by default, the agent tables hidden in the agent view.
- Pipeline: version reasons show rule names instead of 32-character IDs (full text as title). Rules: relative change times.
- Store view: the items come first; the store settings and the attached agents are in a closed section.
- Phone overflow: a visually hidden header label in a scrolling table escaped the scroll box (no positioned ancestor). .table-wrap and .scroll-x now have position: relative. Workspace and store view at 390 px: 0 px overflow.
- No API change, no migration, no new dependency.

Changes (rounds 1 to 4, commits on task-56):
- Navigation: the agent view has a location line (Agents › agent › tab) and one tab bar with four labelled groups: Talk (Chat, Workspace), Activity (Invocations, Approvals, Changes to HA, Cost), Automation (Pipeline, Rules, Schedules), Setup (Definition, Versions, Permissions, Test). All 13 tabs fit at 1440 px. Every agent screen is two steps from the agent list. The agent name in the list opens the chat. The store view has a location line too. At phone width the top bar is one row (the Refresh button shows its icon only).
- Introductions show two lines and a More button (one line on the chat tab, hidden on the chat tab at phone width).
- Chat: the review and compaction buttons sit in the introduction row; their help is a description and a title. The chat panel fills the window. Bubbles show tool calls first, then the reply, then a footer with clock time, cost, Trace, and a status chip only when the turn did not end with Done. Day lines are own virtual rows. System rows are one 28 px line with a source word (Event, Review, Automation) and the start of the request or the result. The list follows a last row that grows. Failure reasons get words (app_stopped: the app stopped during the turn).
- Agent list: a Cost today column (from GET api/inspect/cost?days=1, no API change), relative change times, small Copy and Delete buttons, and a card layout at phone width.
- Invocations: fixed column widths, numbers right-aligned, words for paths (Agent turn, Rule: name), tokens in short form.
- Trace: a header with the agent and the source, and tiles for status, path, start, duration, cost and definition version. Token cells use thousands separators and a one-line formula.
- Cost: tiles (total, mean per day, calls, input tokens with the cache share, output tokens), a day bar chart, tables with a share bar, thousands separators and right-aligned numbers, words for paths and purposes, columns with only zeros hidden, the day-and-agent table closed by default, the agent tables hidden in the agent view.
- Pipeline: version reasons show rule names, not 32-character IDs (full text as title). Rules: relative change times.
- Store view: the items come first; the store settings and the attached agents are in a closed section.
- Phone overflow: a visually hidden header label in a scrolling table escaped the scroll box (no positioned ancestor). .table-wrap and .scroll-x now have position: relative. Workspace and store view at 390 px: 0 px overflow.
- No API change, no migration, no new dependency.
<!-- SECTION:NOTES:END -->
