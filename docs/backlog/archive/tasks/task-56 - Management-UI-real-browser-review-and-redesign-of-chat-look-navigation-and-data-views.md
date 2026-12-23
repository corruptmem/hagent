---
id: TASK-56
title: >-
  Management UI: real-browser review and redesign of chat, look, navigation and
  data views
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 15:50'
updated_date: '2026-11-30 00:10'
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
- [x] #1 A local instance with realistic seed data (several agents, long chat histories with tool calls, many invocations, rules, pipeline versions, knowledge files) is captured with Playwright at phone and desktop width in light and dark mode, for every screen; the task notes list the concrete problems found per screen
- [x] #2 Chat: behaves like a conventional chat app in a real browser (scroll, pinning to the newest message, composer, readable tool calls and system rows, no layout jumps or overflow); screenshots show it with a long history
- [ ] #3 Look: consistent spacing, typography, colour and components across all screens, matching the HA frontend; screenshots before and after for each screen
- [x] #4 Navigation: a clear top-level structure; every screen is reachable in at most two steps from the agent list, and the current location is always visible
- [x] #5 Data views: invocations, costs, rules, pipeline and knowledge views are readable at a glance (sensible columns, units, truncation with full value on demand, empty and error states)
- [x] #6 Existing frontend tests pass, new tests cover the changed behaviour, and mise run check and the smoke test pass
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

Merged impl2 with task-55 (07e6ed0). The peer rows use the new row design: the source shows as the word Peer, and sent messages are an indented quiet line. The PeerMessages test now expects Peer.

Evidence:
- AC1: 29 screens x 390/1440 px x light/dark, first capture in scratchpad folder task56/before (the /tmp quota filled up during the task, so only the 390-dark and 1440-light PNGs stay there). Final capture after the merge: 116 JPEG screenshots in the git-excluded folder .tmp/after of the task-56 worktree (the /tmp quota refused new files), 0 px horizontal overflow on every screen (before: workspace 226 px, store 294-360 px at 390 px).
- AC2 (chatcheck.mjs, real Chrome, local app with 330+ turns): the view starts at the bottom (gap 0 px); a new entry from the API keeps it at the bottom (gap 0); four scroll-up loads add 5.5-7.4k px each above the view and the anchor row stays at the same y (533/533, 778/778 at 390 px; 618/618, 525/525 at 1440 px); Jump to latest shows when scrolled up and returns to the bottom (gap 0); Ctrl+Enter in the composer sends a two-line message, empties the box, and the reply ends at the bottom (gap 0, also 2.5 s later); the composer bottom is at 827/844 px and 883/900 px with no page scroll; cumulative layout shift 0.053 (390 px) and 0.029 (1440 px), all at the first paint, 0 during paging and sending; 15 rows in the DOM.
- AC4: tests 'shows all thirteen tabs in four groups' and 'shows the location' (AgentTabs.test.tsx); screenshots.
- AC5: tests in Others.test.tsx (cost figures, formats, words), Invocations.test.tsx, format.test.ts; screenshots of invocations, cost, trace, rules, pipeline, store.
- Checks: frontend 387 vitest pass, eslint, prettier and tsc clean; ruff and mypy clean; integration typecheck and tests (43 + 10) pass; mise run smoke-app passed. pytest: 2432 passed, 4 skipped, 1 failed: test_workspace_eviction.py::test_output_file_result_lists_evicted_files. The Python code is equal to impl2 (git diff impl2 -- app is empty). The test fails when TMPDIR is on the main disk (the brief asks for that): the new workspace directory counts 4096 bytes there, so the quota minus 64 bytes does not fit. It is not caused by this task.

Open:
- AC3 stays open: the definition form (about 16,800 px at 390 px) and the settings screen keep their task-25 look; this task changed only shared parts there (introductions, navigation, numbers). Nobody compared the screens side by side with the live HA frontend (no live system).
- AC6 stays open until the lead confirms the pytest failure above on impl2.

Decisions: the agent name in the list opens the chat (the main use); the definition stays at agents/<id>. Day lines are own virtual rows, so older pages never move the rows in view. No API change: the agent list reads today's cost from the existing cost route.

Lead: merged into impl2 (1cc048d). On impl2 with TMPDIR on tmpfs, mise run check passes in full (2432 Python incl. the eviction test, 387 frontend), and mise run smoke-app passes, so AC #6 holds. Released as app 0.4.5 on 2026-11-24. AC #3 stays open: the definition form and settings screen need their own redesign, and the look still needs a check inside HA through Ingress.

AC #3 (match the HA look) superseded 2026-11-30 by TASK-73; the other criteria are done. The rest of the UI work continues in TASK-73.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Reviewed every screen of the management UI in real Chrome against a local app with realistic data (real agent turns through a fake OpenRouter and FakeHA, timestamps spread over 14 days), at 390 and 1440 px in light and dark. Fixed the problems found: grouped agent tabs with a location line (every screen two steps from the agent list, the agent name opens the chat), a full-height chat with quiet bubbles (tool calls first, footer with time, cost and trace, status only when not Done), day lines as own rows, one-line system rows, following a growing last row; two-line introductions; a card list for agents with today's cost; aligned invocation columns; trace tiles; cost tiles, day chart, share bars and formatted numbers; rule names in pipeline reasons; store items first; no sideways scroll at 390 px. Merged impl2 (task-55 peer rows fit the design). Verified with a Playwright behaviour check of the chat (pinning, paging without a jump, jump to latest, composer, CLS), 116 screenshots with 0 overflow, 387 vitest tests, lint, types, integration tests and the smoke test. Open: AC3 (definition and settings keep their look, no live HA comparison) and AC6 (one environment-dependent pytest failure in workspace eviction, equal on impl2).
<!-- SECTION:FINAL_SUMMARY:END -->
