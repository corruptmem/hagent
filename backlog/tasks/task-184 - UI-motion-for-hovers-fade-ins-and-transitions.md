---
id: TASK-184
title: 'UI: motion for hovers, fade-ins and transitions'
status: To Do
assignee: []
created_date: '2026-12-07 01:12'
labels:
  - frontend
  - ui
dependencies: []
ordinal: 227000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add short, consistent motion to the management UI: hover and press feedback on buttons, rows, cards and links; fade or slide-in for new chat entries, popovers, menus, panels and screen changes; smooth expand and collapse of step groups. Motion must be quick (about 120-200 ms), use shared tokens, respect prefers-reduced-motion, and must not slow the first paint or cause layout shift.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Shared motion tokens (durations, easing) in the styles, used by every new transition
- [ ] #2 Hover and press feedback on interactive elements; fade-in for chat entries, popovers, menus and panels
- [ ] #3 prefers-reduced-motion turns the motion off
- [ ] #4 No layout shift and no extra render work in long chats; npm run check passes
<!-- AC:END -->
