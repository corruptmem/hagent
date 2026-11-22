---
id: TASK-49
title: Knowledge stores in the shared file explorer
status: To Do
assignee: []
created_date: '2026-11-22 20:38'
labels:
  - feature
  - frontend
dependencies: []
priority: medium
ordinal: 52000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The workspace screen is now a file explorer (folder tree, sortable folder table, breadcrumbs, preview, paging). The knowledge store view still shows a flat item list with its own panel. Knowledge item paths can contain folders, and agent stores grow large. Extract the explorer into shared components and use them for knowledge stores too, keeping the knowledge-specific actions: edit and save a file with version checks, upload and replace documents, delete, version history and restore, and reading large items by section, page or part.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The explorer (folder tree, folder table with sorting and paging, breadcrumbs, preview pane, path in the URL) lives in shared frontend components used by both the workspace screen and the knowledge store view; the workspace screen keeps its behaviour and tests
- [ ] #2 API: a per-folder listing of a store's items (non-recursive, with folder entry counts, paging and a truncation flag), documented in docs/api.md with tests; the existing items routes stay
- [ ] #3 Knowledge store view: folders from item paths, sortable table (name, kind, size, version, updated, updated by agent or user), preview of files (Markdown via the shared renderer) and documents (by page/section/part with navigation through the outline), and the existing actions: edit file with base_version and conflict handling, create file, upload and replace document, delete, history and restore
- [ ] #4 Large stores (thousands of items) stay smooth; vitest tests cover navigation, preview, edit with conflict, upload and delete; help text for new controls
- [ ] #5 Works at phone width and in HA light and dark themes
<!-- AC:END -->
