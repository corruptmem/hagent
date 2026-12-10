---
id: TASK-231.7
title: 'The new look of the design canvas: background, glass cards and the logo'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 22:10'
updated_date: '2026-12-10 22:43'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-231
priority: high
ordinal: 330000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The screens of TASK-231.1 to 231.5 have the layout of the design boards, but not their look. No task named it. The app still has the frosted theme of TASK-162: four colour glows and a grain layer. Each board has one other background (a soft blue field at the top left, a soft amber field at the right, a dot grid of 22 px on #1c1c21), glass cards (a translucent fill with a fine grain, a light top edge, blur 22 px with saturate 150 %, radius 20 px, a soft shadow), and a new logo (a white house with two eyes on a violet rounded square). The lead gives the builder the boards and the background image.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each screen in dark mode has the background of the boards, with no visible bands and no repaint on a scroll (screenshots beside the boards)
- [ ] #2 The cards, panels, menus and popovers have the glass style of the boards; text keeps a contrast of at least 4.5 to 1 on each of them (measured)
- [ ] #3 The top bar, the sign-in or start page and the browser tab show the new logo
- [ ] #4 A long chat still scrolls with no dropped frames that the old style did not have (measurement), and the light theme stays readable
- [ ] #5 The home page with no agents, with agents and with the open menu matches its board in look and layout (screenshots at 1440 and 390 px)
<!-- AC:END -->
