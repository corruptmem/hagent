---
id: TASK-45
title: 'Workspace screen: file explorer with folder navigation and file preview'
status: To Do
assignee: []
created_date: '2026-11-22 14:21'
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
