---
id: TASK-25
title: Visual redesign of the management UI to match Home Assistant
status: To Do
assignee: []
created_date: '2026-11-21 21:01'
labels:
  - frontend
dependencies: []
references:
  - frontend/src/styles.css
  - frontend/src/screens
  - frontend/src/components
priority: medium
type: feature
ordinal: 25000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI works, but its look is basic: about 440 lines of plain CSS, no shared components and simple light and dark support. Nobody has checked it in a real browser yet. Only jsdom tests and the container smoke test cover it.

The UI opens inside HA through Ingress, so it should look like a part of HA. This task gives all screens a consistent look that matches the HA frontend (typography, cards, spacing, colours, controls) and follows the active HA theme and dark mode. The task changes the look and the layout. It does not change features or the management API.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 All screens (agents, agent editor, versions, test panel, inspect screens, knowledge, settings) use one shared set of components and design tokens for colour, type, spacing, radius and elevation
- [ ] #2 The look matches the HA frontend: cards, buttons, inputs, tables, tabs, dialogs, status chips and empty states look like their HA counterparts
- [ ] #3 Inside HA, the UI follows the active HA theme, including a custom theme and its dark mode; outside HA, or if it cannot read the theme, it uses the HA default light or dark theme from the system setting
- [ ] #4 Every screen works at phone width (the HA Companion app) and at desktop width, with no horizontal page scroll
- [ ] #5 Loading, error, empty and saving states have a consistent look on every screen
- [ ] #6 Text and controls meet WCAG 2.2 AA contrast in light and dark mode; all controls work with the keyboard and show a visible focus
- [ ] #7 Each screen is checked in a real browser through Ingress, at phone and desktop width, in light and dark mode; the task notes record the result
- [ ] #8 Existing frontend tests pass; tests cover the theme fallback; the smoke test (`mise run smoke-app`) passes
<!-- AC:END -->
