---
id: TASK-231.7
title: 'The new look of the design canvas: background, glass cards and the logo'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 22:10'
updated_date: '2026-12-11 00:37'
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
- [x] #1 Each screen in dark mode has the background of the boards, with no visible bands and no repaint on a scroll (screenshots beside the boards)
- [x] #2 The cards, panels, menus and popovers have the glass style of the boards; text keeps a contrast of at least 4.5 to 1 on each of them (measured)
- [x] #3 The top bar, the sign-in or start page and the browser tab show the new logo
- [x] #4 A long chat still scrolls with no dropped frames that the old style did not have (measurement), and the light theme stays readable
- [x] #5 The home page with no agents, with agents and with the open menu matches its board in look and layout (screenshots at 1440 and 390 px)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure the scroll of a chat of 300 turns on the old style. Render the boards beside the app and list the differences.
2. Background: compare the board image (AVIF, WebP) with gradients and grain. Use one fixed layer (body::before).
3. Tokens: one token group for each surface kind of the boards: hero glass (home), card (0.88 fill), form card, tile, field, menu, popover. Keep opaque equivalents for contrast.test.ts. Remove the frosted rules of TASK-162.
4. Blur only for the top bar, the composer, the pin bar, the home card and the side panel.
5. Logo: SVG component and favicon, also in the start page.
6. Critical Reply button in red. Composer controls at phone width.
7. Contrast script over the lightest pixel of the background. Measure the scroll again. Screenshots and report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The boards have three kinds of surface, not one. Only the home card is glass with a radius of 20 px. Other cards have an almost opaque fill and a radius of 12 px. The app follows the boards.
The background is CSS gradients with a grain tile, not the image. It is within 2 levels of 255 of the board at 40 sample points. The fixed layer had 0 paints during a scroll of 60 steps on three screens.
Contrast: 6770 visible texts in 34 views, both schemes, 1440 and 390 px. Each text is at 4.5:1 or more (3:1 for large text).
Scroll of a chat of 300 turns, 4 times CPU slowdown, 6 alternating runs: median 151 frames in 5 s before, 198 after. Frames over 34 ms: 28.5 before, 21 after.
The dim greys of the boards are below 4.5:1, so the muted text is lighter than on the boards. Fields keep the 3:1 border.
No sign-in page exists. The start page is the agents list.
npm run check passes. The six structure tests pass.

Correction of the two measurements above. Paint: the background layer has at most 1 paint with 0, 60 and 240 scroll steps, on four screens. The start of the recorder causes that paint, not the scroll. In the chat, the layer of the transcript paints during a scroll, not the background. Contrast: the script measured 36 views. It skips disabled controls and takes the 4th percentile of the pixels. It could not hide two texts, and a separate measurement gives these values: Reply 7.2 dark and 7.5 light, the moving text of a running step 6.2 dark and 5.5 light at its dimmest colour.

2026-12-10 lead: compared the pairs of board and app (Main, Settings, Health, MachineAgentChat, the home page at 390 px) and the light Agents page. They match. Merged. Open: the full check, and the VM.

2026-12-11 lead: Released on the VM on 2026-12-11 (main f6cd1ddf, app 0.6.0). Full check of 6b07826d: all passed except one test with a random request ID that had the last four characters of a fake key. f6cd1ddf changes the fake keys; the 28 test files that use them pass (781).

2026-12-11 lead: the operator asked for the logo on the HA app too. New hagent/icon.png and logo.png. The sidebar takes only a named icon, so panel_icon is mdi:home-circle. They show in HA after the next app release there.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The dark theme has the background, the glass cards, the menus and the icons of the design canvas, and hagent has the new logo. Verified by side-by-side images with the boards, by measured contrast, paint and scroll, by the frontend tests (839), and in a browser on the VM.
<!-- SECTION:FINAL_SUMMARY:END -->
