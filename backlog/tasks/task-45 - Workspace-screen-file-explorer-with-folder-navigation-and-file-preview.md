---
id: TASK-45
title: 'Workspace screen: file explorer with folder navigation and file preview'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 14:21'
updated_date: '2026-11-22 15:12'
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
- [x] #1 API: list one folder (non-recursive) with each entry's kind, size, modified time, and for folders the entry count and total size; paged or capped with a clear truncation flag; and read one file (byte range, content type, size cap) plus a download; both keep the workspace path rules (no symlink following, scope to the agent's workspace) and are documented in docs/api.md with tests
- [x] #2 UI: folder tree on the side, folder contents as a sortable table (name, size, modified), breadcrumb navigation, and a quota bar; large folders (thousands of entries) stay smooth
- [x] #3 Preview pane for the selected file: text and Markdown, JSON pretty-printed with collapsible nodes, CSV as a table with a row cap; large files show the first part with 'load more'; binary files show size and type with a download link
- [x] #4 Delete a file or folder (with the existing confirmation), download a file, copy its workspace path; the tool-results folder groups by turn with readable dates
- [x] #5 Works at phone width and in HA light and dark themes; vitest tests cover navigation, preview types and delete; help text for new controls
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Backend: added GET workspace/folders and workspace/folders/{path} (one folder, not recursive, sorted on the server with folders first, pages of 1 to 1000 entries, count, truncated and next_offset). Each folder entry has entries and total_bytes from one fwalk of the listed folder. Added GET workspace/files/{path} (a part of 1 to 262,144 bytes that never ends inside a UTF-8 character; a part with a NUL byte or bytes that are not UTF-8 is binary and has no content) and GET workspace/download/{path} (streams the checked descriptor; attachment, application/octet-stream, nosniff, CSP sandbox, no-store). All routes reuse the O_NOFOLLOW descriptor chain and the read checks of files.py. docs/api.md documents them. No migration.
Decisions:
- Server paging (200 rows, Load more) replaces list virtualisation. No new dependency. jsdom has no layout, so a virtual list cannot be tested in vitest.
- Markdown uses a small own renderer to React elements (a subset: headings, lists, quotes, code, tables, inline marks, http(s) links only). It never injects HTML.
- The turn date in tool-results is the folder modified time, so it is the time of the last write in the turn, not the turn start. Turn IDs carry no date, and the folder route does not join the turns table.
- The quota bar reads used_bytes and workspace_entries from the first page of the folder route. The old GET workspace route stays for compatibility; the UI no longer calls it.
- The preview sits above the table up to 1599 px and to the right of it from 1600 px. At 720 px or less the screen is one column: preview, tree, table.
- The current folder and file are in the route search (path, file), so Back, breadcrumbs and deep links work.
Evidence: mise run check passed (exit 0): app 1785 passed, 5 skipped; integration 43 and 10 passed; frontend 27 files, 230 tests after the last test. Screenshots: headless Chrome against a local server with the real workspace routes and the built UI, at 390 px and 1440 px, light and dark. The dump of the DOM shows data-scheme=dark and data-scheme=light from the theme fallback (HA default values, no HA parent). The live HA theme bridge was not exercised (no live systems).

Final check after git merge impl2 (already up to date): mise run check exit 0 (app 1785 passed, 5 skipped; integration 43 and 10; frontend 230). One earlier run failed test_rules_python.py::test_n1_scratch_runs_of_one_agent_do_not_overlap on a timing assert (two agents' 0.4 s sandbox runs did not overlap under load). This task does not touch that code; the test passed three times alone and in the next full run.

Review fixes (round 2):
- M1: folder walks stop at max_entries. The listing uses scandir and keeps at most max_entries entries (listing_truncated). The totals walk enters only the listed sub-folders and stops after max_entries entries (totals_truncated). The usage scan uses stop_after (used_partial). A ListingCache per workspace (kept in Workspaces) holds folder data and usage. A workspace change empties it, and results expire after 5 s for sandbox changes that the app does not see. A per-workspace lock lets one folder request run at a time, so refetches hit the cache and do not fill the worker threads. The tree still refetches its open nodes on a change event (events.ts is shared); with the cache each refetch is cheap.
- L1: Markdown tokens have length limits and no line breaks; the table separator is a character-class check; quotes nest at most 10 levels; the parse is memoised; a file over 64 KiB shows as plain text.
- L2: a short read closes the download connection (force_close) so the client sees an error.
- L3: each folder entry has addressable (check_path passes and the name is UTF-8). The UI disables Open and Delete for such entries and the tree hides them. Rows and tree nodes use index-based unique keys.
- L4: the preview reads at least 4 bytes.
- Notes: CSV keeps at most 200 columns; the download CSP is default-src 'none'; sandbox; the download open runs in a task whose descriptor a callback closes after a cancel.
Left as notes: the tree shows only sub-folders on the first page (200 entries) of a folder; offset paging can skip or repeat entries when the folder changes between pages.
Validation: mise run check exit 0 after git merge impl2 (app 1827 passed, 5 skipped; integration 43 and 10; frontend 238).

Lead: independent review (review-45) found 0 high, 1 medium, 4 low, 4 notes; M1, L1-L4 and three notes fixed (1e91988, ba3926e). The Markdown renderer will be consolidated with the chat renderer in task-44. Lead re-ran mise run check after the fixes: passed.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 14:51
---
Proposed follow-ups: (1) Each folder request walks the whole workspace for used_bytes, also for each Load more page and each open tree node, and a change event refetches all of them. Compute the usage only for offset 0, or add a usage route. (2) Entries whose names fail check_path (sandbox-made names, more than 8 parts) show in the table but cannot be opened or deleted (this was true before). (3) Remove GET workspace (full list) from the client and workspaceQuery when no screen uses them.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Rebuilt the workspace screen as a file explorer. The backend has a per-folder listing (sorted and paged on the server, with folder totals), a file read route (UTF-8-safe parts, binary flag, content type) and a download route that the browser never renders. All keep the workspace path rules. The UI has a lazy folder tree, a sortable paged table, breadcrumbs, a quota bar and a preview for text, Markdown, JSON (folding nodes), CSV (500-row cap) and binary files, with Load more, download, copy path and delete. tool-results lists turns newest first, grouped by day. Verified with new pytest route tests (symlinks, hard links, FIFOs, '..', paging, totals, download headers), 18 vitest tests with 5000-entry and 3000-file fixtures, headless Chrome screenshots at 390 px and 1440 px in light and dark, and mise run check.
<!-- SECTION:FINAL_SUMMARY:END -->
