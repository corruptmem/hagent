---
id: TASK-113
title: Syntax highlighting in the code browser
status: Done
assignee:
  - '@claude'
created_date: '2026-12-02 01:32'
updated_date: '2026-12-02 01:49'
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
- [x] #1 Files in the supported languages are highlighted in light and dark themes; unknown types stay plain
- [x] #2 The highlighter loads lazily; the main bundle size does not grow by more than a few kB (state the numbers)
- [x] #3 Large files (above a stated limit) stay plain and fast
- [x] #4 Line numbers stay aligned; long lines scroll inside the block; works at 360 px
- [x] #5 Tests and a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Record a baseline build size.
2. Add highlight.js 11.12.0 (core plus selected languages) behind a dynamic import in a new module src/components/code/.
3. Map file extensions to languages explicitly; unknown types stay plain; no auto-detection.
4. Render the highlighter output as React nodes (DOMParser walk, only hljs spans and text), never innerHTML.
5. Keep the gutter and one pre; show plain text first, then the highlighted text. Plain above 100,000 characters.
6. Token colours in a CSS file of the lazy chunk, light and dark (data-scheme).
7. Tests, README bullet, changes fragment, bundle numbers in notes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Library: highlight.js 11.12.0 (released 2026-08-12), core plus 11 languages: python, ini (TOML), json, yaml, markdown, bash, sql, typescript, javascript, css, xml (HTML).
Bundle (vite build): main JS 851.82 kB to 854.67 kB raw (+2.85 kB), 243.34 kB to 244.57 kB gzip (+1.23 kB). Main CSS unchanged (65.45 kB). New lazy chunk highlighter-*.js 66.04 kB (22.11 kB gzip) and highlighter-*.css 1.77 kB (0.49 kB gzip). grep finds no hljs in the main chunk.
Limit: files above 100,000 characters stay plain (HIGHLIGHT_MAX_CHARS). Server cap is 1 MiB.
Rendering: parseHighlight reads hljs output (spans and escaped text only) into a tree; no innerHTML. Test with <script>/<img onerror> content proves text only.
Colours: CSS variables on .code-source per scheme (data-scheme), contrast 5.68 to 11.98 (light, on #f7f7fa) and 6.08 to 12.16 (dark, on #121216).
Checked with the harness (code-files) at 360 and 1440 px, light and dark: no overflow, lines aligned, long lines scroll in the box.
npm run check: 48 files, 539 tests pass. app/tests/test_changelog.py passes.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
highlight.js core with selected languages, lazy-loaded (+2.9 kB main bundle, 22 kB gzip on demand), light and dark themes with 4.5:1 contrast, plain above 100k characters, output rendered as React elements (no HTML injection). Full check passed. Released in 0.5.17.
<!-- SECTION:FINAL_SUMMARY:END -->
