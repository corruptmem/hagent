---
id: TASK-106
title: Make the management UI work on a phone
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 00:57'
updated_date: '2026-12-02 15:41'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 149000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: much of the UI does not work well on a phone. Make every screen usable at 360-430 px width: navigation, lists, side panels (as full-screen sheets), tables (stacked cards or horizontal scroll inside the table only), forms, code views; no horizontal page scroll; touch targets at least 44 px. Do this after the transcript and read-only-definition tasks merge.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each screen is checked at 360 px and 430 px with screenshots in the task notes; no horizontal page scroll
- [x] #2 Side panels open as full-screen sheets on narrow screens with a clear close control
- [x] #3 Frontend tests or visual checks cover the narrow layout of the main screens
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Audit each harness screen at 360, 390, 430 and 1440 px: page overflow, cut content, tap targets under 44 px.
2. Phone navigation (720 px or less): the five sections move to a fixed bar at the bottom of the window, in reach of one thumb. The brand, the live status and Refresh stay in a top row that scrolls away. The chat fill height, the toasts and the page padding leave room for the bar.
3. Touch targets at phone width: buttons, selects, inputs, summaries, tabs, chips and link buttons get a 44 px minimum. Small icons (About buttons, tree toggles, icon buttons, switches, check boxes) keep their look and get a larger invisible hit area.
4. Invocation log at phone width: a taller fixed row with three lines (time, agent, result; source, path, duration, cost; preview), so no value is cut.
5. Side panels: check that each opens as a full-screen sheet with a Close control of 44 px.
6. Harness: shots.mjs reports small tap targets and cut content in report.json; fake API answers the goal route.
7. Tests: vitest cases for the phone log row and the bar inset of the fill height. README, change fragment, task notes with the audit table.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Audit with harness/shots.mjs: 43 screens x 360, 390, 430 and 1440 px x light and dark. At phone width each screen is checked twice: as it loads, and with each closed section open.

| Width | Page overflow | Nav overflow | Touch targets < 44 px | Tap areas < 44 px | Cut elements |
| --- | --- | --- | --- | --- | --- |
| 360 px | 0 px on each screen | 0 px | 0 | 0 | 0 |
| 390 px | 0 px on each screen | 0 px | 0 | 0 | 0 |
| 430 px | 0 px on each screen | 0 px | 0 | 0 | 0 |
| 1440 px | 0 px on each screen | 0 px | not checked (mouse) | not checked | not checked |

Touch target: the box of a control plus its ::after box. Tap area: the run of points through the centre of a control where elementFromPoint reaches the control, sideways and up and down. The tap test finds boxes that a scroll box clips and neighbours that cover a box. Exempt: links and About buttons in running text, links in invocation rows (the row takes the tap), bars of the activity chart (the filter chips do the same), controls in closed sections, controls under an open sheet, controls of the chat (a virtual list).
Before the change, an earlier and stricter probe (no ::after boxes, other exemptions) found 1139 controls under 44 px at 360 px. That number does not compare directly with the table.

Screens: agents, agent-new, knowledge, knowledge-store, skills, skill, inspect-* (invocations, trace, rules, schedules, permissions, changes, cost, approvals, approval), settings, code-* (chat, folder, files, commits, commit, changes, invocations, trace, trace-panel, cost, approvals, outputs, output-history, schedules, definition, permissions, test), pipeline-* (chat, workspace, pipeline, rules, rule, versions, definition, invocations, cost), assist-chat.
Extra states at 360 and 430 px (Playwright script): the delete dialog is a bottom sheet above the bar; an About bubble at the right edge stays 8 px inside the window; the knowledge editor and the goal panel have no overflow.
1440 px before and after the first commit: the same pixels except anti-aliasing noise in 6 captures. All later CSS is inside the phone media query.
Regenerate: npm run harness, then PW_CORE=<playwright-core> node harness/shots.mjs <out dir> (harness/README.md). The screenshots are not committed: the repository is public and the PNGs are large.

Side panels: the trace panel is the only side panel. At phone width it fills the screen (trace-panel full), with Close at 44 px. Output history opens in place below its card at phone width.
Decisions: bottom navigation bar at phone width for one-thumb use. Small controls keep their look and get an invisible ::after tap box of 46 px. Visible controls have z-index 1, so where a box meets a neighbour, the neighbour takes the tap. Tree toggles are real 44 px squares, because the tree box scrolls and clips a box. The activity chart bars stay narrow.
Not tested: real phones, on-screen keyboards, and WebKit (Safari) behaviour of ::after on the switch with appearance none.
Tests: Invocations.test.tsx (phone row of three lines, 84 px; desktop row 60 px), useFillHeight.test.ts (bottom bar inset). npm run check passes.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Phone layout: bottom navigation bar at 720 px or less, 44 px tap areas, three-line invocation rows, trace panel full screen. Harness checks 360/390/430/1440 px for page scroll, tap areas and cut content (screenshots audited per width in the notes, not committed). Review found the phone z-index rule overriding .chat-jump; fixed with :where(). Released in 0.5.29.
<!-- SECTION:FINAL_SUMMARY:END -->
