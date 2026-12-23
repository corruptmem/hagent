---
id: TASK-66.10
title: Repository index and search
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-12-08 16:56'
labels:
  - code-first
dependencies:
  - TASK-66.8
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: feature
ordinal: 87000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Index the text files of each code agent repository in the existing hybrid search index as source kind `repo`, at each commit and reload point (design section 14). Give the conversation and the client library one `search` over the tree, invocation records and turns.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 Only changed files are embedded again; binary files, files over 1 MiB, ignored files and index excludes are skipped
- [ ] #3 Embedding cost counts toward the agent budget
- [ ] #4 Search results never include another agent's repository or records
- [ ] #5 A test with a hostile symlink and a hard link in the tree proves that the app reads no file outside the tree (design section 5.4) (indexer)
- [ ] #6 The conversation tool search of a code agent goes through the tool executor, and a test proves that an out-of-scope call never reaches another agent's tree, records or turns (moved from TASK-66.8 AC8)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: archived. The harness search tools (smart_search, search_files, find_files) search the repository tree, and search_conversation_history searches turns. A separate embedding index of the tree is not needed.
<!-- SECTION:NOTES:END -->
