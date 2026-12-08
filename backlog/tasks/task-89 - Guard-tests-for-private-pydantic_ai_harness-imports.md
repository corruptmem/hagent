---
id: TASK-89
title: Guard tests for private pydantic_ai_harness imports
status: To Do
assignee: []
created_date: '2026-12-01 06:37'
updated_date: '2026-12-08 16:56'
labels:
  - code-first
dependencies: []
priority: low
ordinal: 132000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Three private pydantic_ai_harness imports in the app have no test that fails loudly when the harness changes them (found in the TASK-77 review, note 11). Add a guard like test_pydantic_ai_private.py for the harness, or replace the imports with public API.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each private pydantic_ai_harness import is listed with a test that fails on a change, or removed
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: the app now has 9 private pydantic_ai_harness imports (cold_reset, compaction_steps, guard, repo_tools, memory_store, conversation, seccomp). test_pydantic_ai_private.py guards only 2 of them.
<!-- SECTION:NOTES:END -->
