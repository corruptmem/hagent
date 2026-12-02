---
id: TASK-107
title: 'Single-column code browser with breadcrumbs, like GitHub'
status: Done
assignee:
  - '@builder-107'
created_date: '2026-12-02 00:58'
updated_date: '2026-12-02 01:32'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 150000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: the Code tab's two-column layout (tree beside file) works poorly. Make it a single column like GitHub's repository browser: a breadcrumb path at the top (each segment navigates up), a folder view that lists entries, and a file view that replaces the list when you open a file; back/up returns to the folder. The URL reflects the path so the browser back button and links work. Keep commits/changes views reachable. Works at phone width.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 One column only: folder listing or file view, never both side by side
- [x] #2 Breadcrumbs with each segment clickable; the URL holds the path; browser back and forward work
- [x] #3 Commit list and uncommitted-changes views still reachable from the Code tab
- [x] #4 Frontend tests for navigation into a file and back out, and for breadcrumbs
- [x] #5 File view keeps line numbers; long lines scroll inside the code block, not the page; works at 360 px (syntax highlighting: none existed; a separate task if the operator wants it)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Files part of CodeView: one column. Breadcrumbs (folder path, or file path with the file as the last segment), then the folder table or the file view, never both. No tree.
2. When file is set, the folder comes from parentOf(file). navigate({search}) pushes history, so browser back and forward work. Router mapping stays unchanged.
3. File view: heading takes focus on open; an Up button returns to the folder. Plain text with line numbers (the UI has no syntax highlighter; see note). Long lines scroll inside .code-source; useScrollFocus on the scroll box; min-width 0 down the chain.
4. Commits and Uncommitted changes stay as they are.
5. Tests: into a file and back out by breadcrumb and Up, history back/forward, no tree.
6. Update help.ts code intro, frontend/README Code view, changes/TASK-107.md.
7. Check 360 px and desktop with the harness; npm run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the one-column Files part in CodeView.tsx: Breadcrumbs (the open file is the last segment), then Folder or FileView, never both. No FolderTree, ExplorerLayout or useTreeState in the Code view; the shared explorer parts stay for Workspace and knowledge.
With file set, the folder is parentOf(file). The router mapping is unchanged. navigate pushes history, so back and forward work.
FileView: 'Up to <folder>' button; the file name heading takes the focus on open. useScrollFocus on the code box.
Fixed: the line-number gutter had no top padding and sat about 8 px above its lines. It now has the padding of the text.
Tests: 5 new tests in CodeView.test.tsx (no tree; into a file and out by Up; breadcrumbs; history back and forward; commits and changes reachable). npm run check: 484 passed.
Harness: added code-folder to shots.mjs. 360 px and 1440 px, light and dark: no sideways overflow; long lines scroll inside the code box.
Open point for AC #3: no syntax highlighter exists in the UI; the file stays plain text with line numbers. See the comment.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @builder-107
created: 2026-12-02 01:00
---
AC #3 says 'keeps syntax highlighting', but the UI has no syntax highlighter (CodeView and frontend/README say so). This task keeps plain text with line numbers and adds no highlighter dependency. A highlighter needs its own task.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Single-column code browser: breadcrumbs, folder list or file view (never both), URL holds the path, Up button, commits and changes still reachable; checked at 360 and 1440 px. No syntax highlighting existed before; left out pending the operator's choice. Full check after merge passed.
<!-- SECTION:FINAL_SUMMARY:END -->
