---
id: TASK-231.9
title: 'Health page and machine panels: small differences from the design'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-11 21:01'
updated_date: '2026-12-11 23:49'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-231
ordinal: 340000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part B) found small gaps. Health: the page column is about 1000 px on the board, 1200 px in the app. The screenshot harness has no GET api/machine/pool route, so the Machine disks card shows an error there. Machine /budget: the board has no help lines under the spend and the daily budget field. Machine /trace: the legend colour of Tool call is orange on the board, yellow in the app.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The Health column has the width of the board at 1440 px
- [x] #2 The harness fake API serves api/machine/pool and the Machine disks card shows in the harness
- [x] #3 /budget has no help lines under the spend and the field (short toggletips are allowed)
- [x] #4 /trace colours match the board legend
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Health: limit the page column to the board width (about 1000 px) in the health section of styles.css only.
2. Harness: add GET api/machine/pool to fakeApi.ts with a seed of the shape in docs/api.md and src/api types.
3. /budget: remove the two help lines in BudgetPanel.tsx. Update machineFilePanels.test.tsx.
4. /trace: change the Tool call colour to the orange of the board where the legend and the bars read it. Compare each legend colour with the board.
5. Shots of health and the budget and trace panels at 1440 and 390 px, dark.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built in commit b8d521b9.
- Health: .health has max-width 1000 px and sits in the middle of the page column (x 220 to 1220 at 1440 px, as on the board). Only the health section of styles.css changed.
- Harness: fakeApi.ts serves GET api/machine/pool from seed/machine.ts (machinePool). The seed has no problem; ?fault=pool gives one override_off problem with the text of the app. harness/README.md names the flag. The Machine disks card shows in the harness.
- /budget: the line under 'Last 7 days' is now a '?' toggletip (only with sub-agents). The line 'This is the default budget of the settings.' is visually hidden: a screen reader still reads it through aria-describedby. A '?' toggletip beside 'Daily budget' tells that an empty field gives the default. The line for an empty field while you edit stays: it is the result of the edit, not help. Texts in help.ts (MACHINE_BUDGET_TEXT).
- /trace: new tokens --hg-trace-model #338ced, --hg-trace-tool #e76624 and --hg-trace-channel #00a888, the board legend colours, the same in both schemes. The legend and the bars read them. Other stays grey.
- shots.mjs: the budget-low screen finds the field by its role, because the toggletip button also has the name 'Daily budget'.
- Tests: machineFilePanels.test.tsx (toggletips, hidden default line, save status line).
- Shots: briefs/build-231.8-9-shots/health-*, machine-panel-budget-*, machine-panel-trace-*.

2026-12-11 lead: merged into main (local, not pushed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Health column at 1000 px, the harness serves api/machine/pool, /budget help lines moved to toggletips, /trace colours from the board legend. Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
