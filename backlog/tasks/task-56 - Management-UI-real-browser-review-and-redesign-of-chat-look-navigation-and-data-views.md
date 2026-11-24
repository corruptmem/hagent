---
id: TASK-56
title: >-
  Management UI: real-browser review and redesign of chat, look, navigation and
  data views
status: To Do
assignee: []
created_date: '2026-11-24 15:50'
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
