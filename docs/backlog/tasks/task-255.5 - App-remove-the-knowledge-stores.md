---
id: TASK-255.5
title: 'App: remove the knowledge stores'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-31 02:56'
labels:
  - machine
  - app
  - cleanup
dependencies:
  - TASK-255.4
parent_task_id: TASK-255
ordinal: 383000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Machine agents have no knowledge stores. Remove the knowledge package, sqlite-vec, the embedding model settings, the knowledge routes and screens and their tests. A new migration drops the knowledge tables.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No module, route, setting, screen or dependency of the knowledge stores remains
- [x] #2 A new timestamp migration drops the knowledge tables
- [x] #3 The touched tests, ruff and mypy pass
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Builder removed knowledge/ and builtin/, sqlite-vec and pypdf (c3f68271, ecf78471; docs 97f66e85). Migration 20261223002654. The knowledge functions of the client library stay and fail with tool_removed. The VM has only the two built-in reference stores. Report: rm-pipeline HEAD 6205ae90, not pushed and not merged. Lead check 2026-12-23: the full mise run check on the branch ended with exit 0 (without the Incus tests and the image build). Read-only check of the VM database: no machine agent has rows in code_repo_events, search_passages or knowledge_stores.

2026-12-25 backlog review at 6339f742. Criterion 2: test_migration_drop_knowledge.py. Criterion 3: the touched tests, ruff and mypy pass. Criterion 1 stays open: tools/knowledge_tools.py stays for the client library, and each call fails with tool_removed. TASK-261.5 removes the client library.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The knowledge stores are gone, and TASK-261.5 removed the last file (tools/knowledge_tools.py). Checked in the source at 94c43f17.
<!-- SECTION:FINAL_SUMMARY:END -->
