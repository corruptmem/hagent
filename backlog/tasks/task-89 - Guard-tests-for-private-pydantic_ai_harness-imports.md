---
id: TASK-89
title: Guard tests for private pydantic_ai_harness imports
status: In Progress
assignee: []
created_date: '2026-12-01 06:37'
updated_date: '2026-12-09 02:52'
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
- [x] #1 Each private pydantic_ai_harness import is listed with a test that fails on a change, or removed
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. List each private pydantic_ai_harness import in app/src (a name or module with a leading underscore). 2. Replace an import with public API where the harness offers it. 3. Extend the guard test so each remaining private import is listed and fails loudly on a change.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: the app now has 9 private pydantic_ai_harness imports (cold_reset, compaction_steps, guard, repo_tools, memory_store, conversation, seccomp). test_pydantic_ai_private.py guards only 2 of them.

app/src now has 7 private pydantic_ai_harness modules with 16 names (seccomp, compaction _reset_compaction and _shared, file_system._access, memory._store, repo_context._loader). conversation.py now imports ContextFile from the public pydantic_ai_harness.repo_context. test_pydantic_ai_private.py: the ast import reader now also covers pydantic_ai_harness; PRIVATE_IMPORTS lists each private module with its names and user files, and the test fails on an unlisted module, an unlisted name or a changed user set. HARNESS_SHAPES pins the parameters, dataclass fields or type of each name. Removed the test of _judge.tool_call_prompt: the app no longer uses it (TASK-159 removed the judge guard). Tests: test_pydantic_ai_private.py and test_code_conversation.py, 175 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each private pydantic_ai_harness import of the app is now listed in test_pydantic_ai_private.py with its names, user files and a pinned shape (parameters, fields or type); an unlisted import or a change fails the test. ContextFile now comes from the public module. Verified: 175 tests passed, ruff and mypy clean.
<!-- SECTION:FINAL_SUMMARY:END -->
