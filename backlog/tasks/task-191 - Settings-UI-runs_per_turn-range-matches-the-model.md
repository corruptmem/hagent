---
id: TASK-191
title: 'Settings UI: runs_per_turn range matches the model'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 02:25'
updated_date: '2026-12-09 05:08'
labels:
  - frontend
  - bug
dependencies: []
priority: low
ordinal: 234000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The Settings UI allows sandbox runs_per_turn 1 to 20, but the model allows 1 to 10000 and the default is 1000 (frontend/src/screens/Settings.tsx).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The UI range and help text match the model range and default
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Set the runs_per_turn input range and help text to the model range (1 to 10000, default 1000) in the code and pipeline sandbox settings.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Done on branch harness-settings (45a55d8a): the sandbox field Default runs per turn has max 10000; help says 1 to 10,000, empty 1000, as the model. Test: Settings.test.tsx 'allows up to 10000 sandbox runs in one turn'.
<!-- SECTION:NOTES:END -->
