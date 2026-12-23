---
id: TASK-204
title: Retention of code_turns and code_turn_tool_calls rows
status: To Do
assignee: []
created_date: '2026-12-07 16:33'
updated_date: '2026-12-08 16:56'
labels: []
dependencies: []
priority: low
ordinal: 247000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
No code deletes code_turns or code_turn_tool_calls rows; TASK-66.16 covers only tool_audit read rows. Found in the TASK-66.8 audit.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Old rows are removed by age or by a cap per agent, with a test
- [ ] #2 The inspect API and the UI handle a removed turn
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: archived as a duplicate. TASK-66.16 covers the retention of code_turns and code_turn_tool_calls (see its notes).
<!-- SECTION:NOTES:END -->
