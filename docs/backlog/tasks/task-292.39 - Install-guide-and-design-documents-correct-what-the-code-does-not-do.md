---
id: TASK-292.39
title: 'Install guide and design documents: correct what the code does not do'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 21:11'
labels:
  - review
  - docs
dependencies: []
parent_task_id: TASK-292
priority: low
type: docs
ordinal: 511000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The backup step of an update loses the way back at the second update. Some documents describe old behaviour, and some code and help texts have no user.

Source: code review of 2026-12-30, findings F74, F84, F85, F86, F87, F88. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The backup command of the update section gives a new folder at each update.
- [x] #2 The update section names where the notes of an unreleased `main` are.
- [x] #3 No key of `help.ts` and no rule of `motion.css` is unused, and the web README names no removed code.
- [x] #4 The event table of `docs/api.md` has a row for the topic `programs`.
- [x] #5 `docs/design-machine.md` gives the true default egress list, and `docs/design.md` describes the hold after a refused channel call.
- [x] #6 The UI shows the divider, or the documents and `chat_entries` hold no divider.
- [x] #7 The table 'The export leaves out' of the install guide has rows for the access of connected programs and for `machine-proposals/`.
- [x] #8 `providers/breakpoints.py` holds no code that nothing reaches.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "perf"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The install guide and the design documents say what the code does. Unused help texts and motion rules are gone, and a test finds new ones. On main in d1c46b65.
<!-- SECTION:FINAL_SUMMARY:END -->
