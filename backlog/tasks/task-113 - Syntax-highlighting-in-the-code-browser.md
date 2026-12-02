---
id: TASK-113
title: Syntax highlighting in the code browser
status: To Do
assignee: []
created_date: '2026-12-02 01:32'
labels: []
dependencies: []
priority: low
type: feature
ordinal: 156000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator wants syntax highlighting in the file view of the Code tab (TASK-107 has no highlighter; files show as plain text with line numbers). Pick a small, maintained highlighter (for example Shiki with a minimal language set loaded on demand, or highlight.js core with selected languages), lazy-loaded so the main bundle does not grow; support at least Python, TOML, JSON, YAML, Markdown, shell, SQL, TypeScript; light and dark themes that match the app; plain text above a size limit.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Files in the supported languages are highlighted in light and dark themes; unknown types stay plain
- [ ] #2 The highlighter loads lazily; the main bundle size does not grow by more than a few kB (state the numbers)
- [ ] #3 Large files (above a stated limit) stay plain and fast
- [ ] #4 Line numbers stay aligned; long lines scroll inside the block; works at 360 px
- [ ] #5 Tests and a changes/ fragment
<!-- AC:END -->
