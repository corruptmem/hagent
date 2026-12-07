---
id: TASK-200
title: 'Brain storage: delta log per step, no app-authored brain commits'
status: To Do
assignee: []
created_date: '2026-12-07 16:00'
updated_date: '2026-12-07 16:01'
labels:
  - performance
  - app
dependencies:
  - TASK-193
priority: high
ordinal: 243000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each step of a code turn rewrites the full conversation snapshot (.hagent/history/<run>/snapshots/<step>.json, 7.7 MB at step 148 of one live turn), and the app makes its own brain commit (author app) at turn start and turn end. Operator decision 2026-12-07: (1) store each step as an append to a live delta log (a base at the run start and at each reset or compaction, then the new messages of each step), outside the commit path while the turn runs; (2) the app makes no brain commits of its own any more: when the agent commits, the app adds the current brain folder to that same commit (the brain rides on agent commits). The repository stays the full agent brain (2026-11-28 decision); update the ADR/design with the new commit ownership. Prefer a harness option for the step store if Pydantic AI harness has one. Folds in TASK-193.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each step appends only its new messages; a reset or compaction writes a new base; resume and the next turn rebuild the exact message list (byte-identical request prefix, thinking blocks and tool pairs intact)
- [ ] #2 A crash mid-turn resumes from the live log on disk without git
- [ ] #3 The app makes no commit with author app; each agent commit carries the brain folder at that moment; .hagent stays read-only to the agent
- [ ] #4 The prune finds the run to keep from run metadata, without parsing message histories (TASK-193 AC1)
- [ ] #5 Transcript, inspect, cold reset, ResetCompaction steps file and the snapshot-based UI keep working; old snapshot-format runs still load (migration or reader)
- [ ] #6 Write volume per turn and commit count measured before and after on a recorded long turn
- [ ] #7 Design and ADR updated in ASD-STE100
<!-- AC:END -->
