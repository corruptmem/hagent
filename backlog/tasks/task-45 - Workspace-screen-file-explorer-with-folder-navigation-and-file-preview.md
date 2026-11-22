---
id: TASK-45
title: 'Workspace screen: file explorer with folder navigation and file preview'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 14:21'
updated_date: '2026-11-22 14:24'
labels:
  - feature
  - frontend
dependencies: []
priority: medium
ordinal: 48000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The workspace screen lists the whole tree at once and cannot show file contents, so it is unusable with thousands of tool-result files. Rebuild it as a file explorer: a folder tree and a folder listing, breadcrumbs, sorting, and a preview of the selected file, backed by a per-folder listing and a file read route.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 API: list one folder (non-recursive) with each entry's kind, size, modified time, and for folders the entry count and total size; paged or capped with a clear truncation flag; and read one file (byte range, content type, size cap) plus a download; both keep the workspace path rules (no symlink following, scope to the agent's workspace) and are documented in docs/api.md with tests
- [ ] #2 UI: folder tree on the side, folder contents as a sortable table (name, size, modified), breadcrumb navigation, and a quota bar; large folders (thousands of entries) stay smooth
- [ ] #3 Preview pane for the selected file: text and Markdown, JSON pretty-printed with collapsible nodes, CSV as a table with a row cap; large files show the first part with 'load more'; binary files show size and type with a download link
- [ ] #4 Delete a file or folder (with the existing confirmation), download a file, copy its workspace path; the tool-results folder groups by turn with readable dates
- [ ] #5 Works at phone width and in HA light and dark themes; vitest tests cover navigation, preview types and delete; help text for new controls
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Backend: add folder listing routes (GET workspace/folders and workspace/folders/{path}). Non-recursive, sorted on the server (name, size, modified; folders first), paged with offset and limit, with count, truncated and next_offset. Each folder entry gets its entry count and total size from one walk of the listed folder. The response also holds the quota data.
2. Backend: add a file read route (GET workspace/files/{path}) with offset and length, a size cap, a content type and a binary flag. Add a download route (GET workspace/download/{path}) that streams the checked descriptor as an attachment with nosniff and a sandbox CSP.
3. Both routes reuse the descriptor chain with O_NOFOLLOW and the read checks of files.py. Tests in test_workspace.py cover symlinks, hard links, FIFOs, '..', paging, folder totals and the download headers. Update docs/api.md.
4. Frontend: rebuild the Workspace screen as an explorer: a lazy folder tree, a sortable paged table, breadcrumbs, a quota bar and a preview pane. The current folder and file go in route search params. Query keys stay under ['workspaces', id].
5. Preview: text, Markdown (own small renderer to React elements, no HTML injection), JSON with collapsible nodes, CSV table with a row cap, 'load more' for large files, binary with size, type and download link.
6. Actions: delete with the existing dialog, download, copy path. The tool-results folder lists turn folders newest first with a readable date (folder modified time; turn IDs carry no date).
7. Help text in help.ts, scoped styles with --hg-* tokens and a phone-width layout. Vitest tests with a 5000-entry fake folder, navigation, preview types and delete.
8. Merge impl2, run mise run check, record notes and the final summary.
<!-- SECTION:PLAN:END -->
