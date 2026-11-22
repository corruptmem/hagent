---
id: TASK-49
title: Knowledge stores in the shared file explorer
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 20:38'
updated_date: '2026-11-22 21:16'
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
- [x] #1 The explorer (folder tree, folder table with sorting and paging, breadcrumbs, preview pane, path in the URL) lives in shared frontend components used by both the workspace screen and the knowledge store view; the workspace screen keeps its behaviour and tests
- [x] #2 API: a per-folder listing of a store's items (non-recursive, with folder entry counts, paging and a truncation flag), documented in docs/api.md with tests; the existing items routes stay
- [x] #3 Knowledge store view: folders from item paths, sortable table (name, kind, size, version, updated, updated by agent or user), preview of files (Markdown via the shared renderer) and documents (by page/section/part with navigation through the outline), and the existing actions: edit file with base_version and conflict handling, create file, upload and replace document, delete, history and restore
- [x] #4 Large stores (thousands of items) stay smooth; vitest tests cover navigation, preview, edit with conflict, upload and delete; help text for new controls
- [x] #5 Works at phone width and in HA light and dark themes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Backend: add GET api/knowledge/stores/{id}/folders[/{path}] (non-recursive, case-insensitive prefix, folders first, sort name/kind/size/version/updated/updated_by, offset/limit paging, truncated/next_offset, folder entries and total_bytes). Service reads only metadata columns. Read route adds the outline to every item read (API only, not the agent tool). Tests in test_knowledge_stores.py; docs/api.md.
2. Frontend: move the generic explorer parts (FolderTree, Breadcrumbs, FolderTable with sortable columns, pager, layout and tree state hooks, FileBody renderers, JsonTree, csv, path helpers) to src/components/explorer/. Workspace uses them and keeps its tests.
3. Knowledge: store route takes path and file in the URL search. StoreView shows the explorer: tree and table from the folder route, preview pane with Markdown via the shared renderer, part/page/section navigation through the outline, edit with base_version and conflict handling, create file in the open folder, upload into the open folder, replace, delete, history and restore. Help text in help.ts.
4. Vitest: navigation, preview, edit with conflict, upload, delete, history, thousands of items. README and docs updates. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Backend: GET api/knowledge/stores/{id}/folders[/{path}] lists the direct entries of a folder (non-recursive). It reads only the metadata columns, groups folders by case-insensitive name, escapes '_' in the LIKE prefix, sorts folders first by name/kind/size/version/updated/updated_by, and pages with offset/limit (1-1000), truncated and next_offset. A folder entry has entries and total_bytes. A folder with no items gives an empty list (folders are virtual). The items route stays. The management read route now returns the outline (max 200) on every read; service.read takes with_outline, so the knowledge.read tool output does not change. Tests: app/tests/test_knowledge_folders.py (5 tests, incl. 5300 items paged in under 2 s, '_' wildcard, case, file and folder with one name, tool read without outline).
Frontend: src/components/explorer/ holds Explorer.tsx (Breadcrumbs, FolderTable, FolderPager, ExplorerLayout), FolderTree.tsx (generic, takes a useLevel hook), hooks.ts, FileBody.tsx (Markdown/JSON/CSV/text with the 64 KiB and 500-row caps), JsonTree, csv, paths. Workspace uses them; Workspace.test.tsx changed only two import paths and its 23 tests pass. Shared notes renamed workspace* -> explorer* in help.ts.
Knowledge: /knowledge/$storeId takes ?path=&file=. StoreView shows the explorer with columns name, kind, size, version, changed, by (agent name from api/agents). ItemPreview renders through FileBody, has Section (outline), part and page navigation, Edit only on the whole text of a one-part file (never on a section, page or part), conflict alert with Load the current version, Replace document, Delete (dialog in StoreView with base_version), History in a lazy disclosure (open at once for a deleted path). Upload and New file use the open folder. A built-in store shows no change actions (conservative choice; the server refuses them anyway). After the delete of the last item of a folder, the explorer opens the parent folder.
Tests: Knowledge.test.tsx 24 tests, incl. 3400-item fake with server-side sort and paging (Load more, tree of 400 folders with the more-folders note), Markdown safety, section/page/part navigation, no edit on a section, upload into a folder, delete from the table, conflict, restore by path and by ?file=.
AC5 evidence: local app (fake HA URL 127.0.0.1:9, no provider keys, temp data dir, removed afterwards) with 1507 items; headless Chrome screenshots at 390 px wide in light and dark (prefers-color-scheme) and at 1400 px. Layout stacks to one column, table scrolls inside TableWrap, no page overflow, tokens follow both schemes. The HA theme bridge itself was not exercised (no HA parent frame); it uses the same tokens as every other screen.
Checks: mise run check passed after git merge impl2 (pytest 1864 passed, vitest 329 passed, ruff, mypy, integration).

Review round 1: (1) The whole-item read has no placeholder data. Edit requires a server response with no section, page or part, one part, and no placeholder; the save sends the version and text captured when Edit started. Test: section, then whole item with a held read: no Edit until the whole text arrives, PUT sends the whole text. (5) The item body is keyed by section only, so a new version keeps the editor and the draft; a note names the new version and the save fails with version_conflict (test with a change event). (3) sort=updated_by groups user changes before agent changes, then by name (backend test, docs/api.md, help text). (4) The route drops empty path parts in ?path= and ?file=. (7) Tree open state, highlight and row selection use lower-case keys in the store view. (6) Outline headings read through the new heading query parameter, which never reads a part or a page (backend and vitest tests). (2) The per-request subtree scan is documented in docs/design.md 13.4, docs/api.md and service.py. mise run check passed after git merge impl2 (pytest 1865 passed, vitest 333 passed).

Independent review: one must-fix (editor could save section text over the whole file) and optional items; all fixed in 716d057. Merged into impl2; mise run check (1865 app, 333 frontend) and smoke-app passed. Released in app 0.3.6.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Knowledge stores now use the shared file explorer. New folder listing route (docs/api.md) with tests; the read route returns the outline. The workspace explorer moved to src/components/explorer and keeps its tests. The store view has folders, a sortable paged table, Markdown preview, part/page/section navigation, edit with base_version and conflict handling, create, upload into the open folder, replace, delete, history and restore. Verified with pytest, vitest (24 knowledge tests with thousands of items), mise run check, and headless Chrome screenshots at phone width in light and dark.
<!-- SECTION:FINAL_SUMMARY:END -->
