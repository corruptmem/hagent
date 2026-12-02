---
id: TASK-107
title: 'Single-column code browser with breadcrumbs, like GitHub'
status: To Do
assignee: []
created_date: '2026-12-02 00:58'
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
- [ ] #1 One column only: folder listing or file view, never both side by side
- [ ] #2 Breadcrumbs with each segment clickable; the URL holds the path; browser back and forward work
- [ ] #3 File view keeps syntax highlighting and line numbers; long lines scroll inside the code block, not the page; works at 360 px
- [ ] #4 Commit list and uncommitted-changes views still reachable from the Code tab
- [ ] #5 Frontend tests for navigation into a file and back out, and for breadcrumbs
<!-- AC:END -->
