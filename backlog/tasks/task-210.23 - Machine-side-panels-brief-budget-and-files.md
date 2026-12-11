---
id: TASK-210.23
title: 'Machine side panels: brief, budget and files'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 08:04'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.22
  - TASK-210.14
parent_task_id: TASK-210
ordinal: 304000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /brief, /budget and /files panels of the machine agent screen. /brief edits the brief with Save and Revert. /budget shows spend today against the daily budget, a 7-day bar chart, spend by source (models, HA, other) and the daily budget field in the Settings field style (label, field with USD, per-field Save and Revert). /files is the file browser of TASK-210.14 in the panel: breadcrumbs, directory list, text view with line numbers, a note for binary files, and download. The design is the board 'Machine agent – /brief, /budget and /files panels' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Brief Save writes a new definition version; Revert restores the saved text (test)
- [x] #2 Budget shows today, the limit, 7 days and the sources from the app's own cost records; Save changes the daily budget (test)
- [x] #3 Files meets the acceptance criteria of TASK-210.14 inside the panel
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Brief: pin the version and the text at the first edit. Save sends that version. After a version conflict, compare the brief of the app with the pinned text. If it is equal, save on the new version. If it is not, ask the operator. Keep the draft outside the panel, so that a close or a live update does not remove it.
2. Budget: add GET api/agents/{id}/usage/week to the providers package. It gives 7 budget days and the sources of today from provider_calls, with the same agents and the same day border as the budget check. The sources are: each model, Home Assistant (a count, no cost) and other (embeddings and sub-agents). The priced rows add up to the spend of today.
3. Budget panel: the spend, the bar, the reserved part, the 7-day chart, the sources and the daily budget field with Save and Revert. Save uses the version check. A budget below the spend of today shows what happens.
4. Files: see TASK-210.14.
5. Add the routes to the screenshot harness. Compare the three boards with the app at 1440 and 390 px.
6. Tests, docs/api.md, changes/TASK-210.23.md, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch machine-panels-2. The new route GET api/agents/{id}/usage/week gives the days and the sources. No row "other" is necessary: sub-agents and embeddings each have a row, and the rows add up to the spend of today. frontend/src/harnesses/machine/fieldDraft.ts keeps text that is not saved and stops a save over a change of another tab.

Review fixes. A change of the budget alone makes no version of the machine and no wake (docs/design-machine.md section 11.1). The default agent reads GET /self every 30 s and goes on with the new budget. Open point: GET /self does not give the budget of all machine agents, so a higher value of that budget does not release the waiting items before the next budget day. The limit for the number of definition-change versions is another task.

2026-12-11 lead: one independent review (no blocker, 8 findings) and one fix round. Merged (2ce13ffc), full check PASS, released on the VM. The three panels open there with real data at 1440 and 390 px, with no page error and no sideways scroll. A change of the budget (0.5, 0.55, 0.5) made no wake and no machine version, and /hagent/budget.json had each new value.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /brief, /budget and /files panels follow the design. A save of the brief makes a new version and asks before it replaces another text; the budget shows the same numbers as the meter; a change of the budget alone makes no machine version and no wake.
<!-- SECTION:FINAL_SUMMARY:END -->
