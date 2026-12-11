---
id: TASK-210.41
title: >-
  Machine composer: option menu with hints, budget percent, one row on a phone,
  a trace link on each step
status: Done
assignee:
  - '@builder'
created_date: '2026-12-11 21:01'
updated_date: '2026-12-11 23:49'
labels:
  - machine
  - frontend
dependencies: []
parent_task_id: TASK-210
ordinal: 341000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part B), board MachineAgentChat. A composer option is a menu button with its label and value ('Model  Fast'); the menu shows each choice with a hint line. The protocol has no hint for a choice today. The budget meter shows a percent and the amount in its tooltip. At 390 px the composer controls take one row. Each step line has a hover link 'Open the trace of this step'.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A harness option choice can carry a hint; the protocol doc, the app check and the UI support it (test)
- [x] #2 The option control is a menu button with label and value, and the menu shows the hints (test)
- [x] #3 The budget meter shows a percent; the tooltip has the amount
- [x] #4 At 390 px the composer controls fit on one row with no overflow (screenshot)
- [x] #5 Each step has a hover link that opens the trace at its turn (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: optional hint on a choice (plain text, one line, no control characters, 1 to 80 characters); docs design-machine 5.7.7 and api.md; app tests.
2. UI: option menu button (label + value) with a portal menu of menuitemradio items and hint lines; keyboard as NewAgentButton.
3. Budget meter: percent (<1%), tooltip 'X of Y USD today'.
4. Phone: composer controls on one row; options shrink and scroll inside the row.
5. Step hover link 'Open the trace of this step' opens /trace at its turn.
6. Tests, screenshots at 1440 and 390 px, change fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build (commit d258e550):
- App: a choice of a message option takes an optional hint. The check (options.py) allows 1 to 80 characters of one line with no control characters (C0, DEL, C1). It strips the spaces at the two ends. A declaration with no hint stays the same. Tests: app/tests/test_machine_options.py, test_machine_chat.py.
- Docs: design-machine 5.7.7 (field rules, example, composer text), section 18 (step trace link), api.md (example), channel_index.py (PUT /messages/options).
- UI: a choice is a menu button with label and value. The menu is in a portal on the body (role menu, menuitemradio). It shows the hints as plain text. ArrowUp, ArrowDown, Home, End, Escape and a click outside work as in the other menus. Test: machineShell.test.tsx.
- UI: the budget meter shows a percent ('<1%' below 1 %). The tooltip and the accessible name have the amount ('0.0014 of 0.25 USD today'). A budget of 0 shows 100%.
- UI: at 390 px the composer controls take one row. The fixed controls take 210 px of 342 px. The model chip and the options give way; the options scroll sideways in their part of the row, with a fade at the right edge. The page and the row have no overflow; shots.mjs finds no small target and no missed tap.
- UI: each step line has 'Open the trace of this step'. It opens /trace at the turn of the step (the trace of the post, else of the turn). A step with no trace has no link. The span is not selected: TraceTimeline has no initial selection.
- Harness: new screens machine-option-menu and machine-step-trace. Screenshots: briefs/build-210.41-shots/.
- The default agent of the machine image declares no options. The image does not change.

2026-12-11 lead: merged into main (local, not pushed). No image change.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Harness option choices carry an optional hint (protocol, app check, UI); the option is a menu button with hints; budget meter in percent; composer on one row at 390 px; a trace link on each step. Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
