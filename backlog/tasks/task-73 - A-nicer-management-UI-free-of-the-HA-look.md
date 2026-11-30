---
id: TASK-73
title: 'A nicer management UI, free of the HA look'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-30 00:10'
updated_date: '2026-11-30 01:19'
labels:
  - frontend
dependencies: []
priority: high
ordinal: 112000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-11-30: make the UX much nicer; the UI may deviate from the Home Assistant standards, the goal is something pleasant to use. Supersedes the HA-matching goal of TASK-25 and TASK-56 AC #3. Scope: all screens (agent list, agent screen with its tabs, chat, Code tab, invocations and traces, cost, knowledge, settings, approvals). Do a design pass first: a small design system (type scale, spacing, colour tokens for light and dark, components such as cards, tables, tabs, badges, code blocks, collapsibles, empty and error states), then apply it screen by screen. Keep the app usable at phone width inside the HA Ingress frame and in its own browser tab. Use the Playwright seed setup from TASK-56 for screenshots before and after in light and dark mode at phone and desktop width. Coordinate with TASK-71 (invocations of code turns) and TASK-72 (code agent chat transcript): build after both merge, and restyle their screens too. No new heavy dependencies without a reason in the notes.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A design system (tokens and shared components) exists in the frontend, documented in frontend/README.md, and every screen uses it
- [ ] #2 Screenshots before and after of every screen, light and dark, phone and desktop width, are in the task notes or a linked artifact
- [ ] #3 Navigation, chat, code view, invocations and cost read at a glance: the notes list the problems found per screen and how each was fixed
- [ ] #4 mise run check and the smoke test pass
<!-- AC:END -->
