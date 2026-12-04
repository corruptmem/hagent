---
id: TASK-148
title: 'Goal write fails: the temp file is gone before the rename'
status: To Do
assignee: []
created_date: '2026-12-04 13:47'
labels:
  - app
  - bug
dependencies: []
priority: medium
ordinal: 191000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-04 13:02:47 the live app logged two 'the goal write failed' errors 24 ms apart for one code agent, right after an operator-instructions change reset its goal: FileNotFoundError in repos/brain.py _write_json, os.replace of tree/.hagent/.goal-<random>.tmp -> goal.json, temp file missing. Something removed the temp file between its write and the rename (a concurrent tree cleanup, reset or commit), or two writers raced. Find the cause and make goal writes safe against concurrent tree operations.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The cause is found and described in the task notes
- [ ] #2 Concurrent goal saves and tree operations (commit, cleanup, reset, restore) cannot lose or fail a goal write; a test reproduces the race
- [ ] #3 A failed goal write is retried or reported to the agent and the operator, not only logged
<!-- AC:END -->
