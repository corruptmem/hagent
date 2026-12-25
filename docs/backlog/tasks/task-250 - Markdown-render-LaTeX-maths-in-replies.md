---
id: TASK-250
title: 'Markdown: render LaTeX maths in replies'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-14 02:55'
updated_date: '2026-12-25 21:09'
labels:
  - frontend
dependencies: []
ordinal: 368000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Models often write maths as LaTeX inside Markdown: $...$ and \(...\) inline, $$...$$ and \[...\] as blocks. The safe Markdown renderer (frontend/src/components/Markdown.tsx) shows these as raw TeX. Render them as typeset maths in all Markdown views (chat replies, machine chat, workspace preview), without weakening the renderer's safety bounds.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Inline $x$ and \(x\), and block $$x$$ and \[x\] (also over several lines), render as typeset maths
- [x] #2 Currency and other plain dollar signs (for example 'costs $5 and $10') stay text
- [x] #3 Maths inside code spans and code blocks stays code
- [x] #4 The maths library loads only when a text has maths; a text without maths does not load it
- [x] #5 Bad TeX shows as its source text, not as an error; untrusted input cannot make links, HTML or unbounded work (trust off, size and expansion limits)
- [x] #6 Tests cover the delimiters, the currency rule, code exclusion, bad TeX and the size limit; changes/ fragment added
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add katex as a dependency. Load it with a cached dynamic import in its own chunk, with its CSS and fonts.
2. Add a maths component. It shows the TeX source until KaTeX loads. Then it shows the KaTeX output. On a parse error or an over-long expression it shows the source.
3. Find inline maths ($...$, $$...$$, \(...\)) in one pass per line. Code spans and escapes win. Emphasis never closes inside maths.
4. Find block maths ($$...$$, \[...\]) in blocks(). A block can span lines, and can sit in a list item or a quote. An unclosed block falls back to a paragraph.
5. Tests, fragment, README, bundle check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch math, commit 6a2063a7. Not merged.
- Added katex 0.19.1. src/components/math/katexRender.ts is its own chunk, with the KaTeX CSS and fonts. loadMath keeps the one import. MathTeX shows the source as code until the chunk loads.
- Markdown.tsx: mathSpans finds inline maths in one pass per line. Escapes and code spans come first. Emphasis never closes inside maths. mathBlock finds block maths. A block with no closer before a blank line stays text. Both scans are linear (memo per mark).
- renderTex: throwOnError true with a catch, a trust function that refuses each command and records the refusal, strict ignore, maxSize 20, maxExpand 1000, MAX_TEX 2000. A parse error, a refused command and an over-long expression show the source.
- Tests: MarkdownMath.test.tsx (real KaTeX), MarkdownMathLoad.test.tsx (mocked loader), 8 new cost cases in Markdown.test.tsx. npm run check passed: 94 files, 1162 tests. Structure tests passed: 43.
- Build: the main chunk holds no KaTeX code. The KaTeX chunk is 259 kB (78 kB gzip). The fonts add 1.2 MB to dist (woff2, woff and ttf).
- The task file is untracked in the main checkout, not on branch math.

Commit 41c1e1e1 on math:
- The next unescaped $ after an opener now decides. When it cannot close, the opener is text. In 'It costs $5. Then $x$' only $x$ is maths (tested).
- One text typesets at most 200 expressions (MAX_MATHS). Each further expression shows its source. Reason: with KaTeX loaded, 16,000 inline expressions took more than 4 s. With the cap: 1.1 s.
- New cost cases run with KaTeX loaded. npm run check passed: 1167 tests. The main chunk still holds no KaTeX code.

2026-12-25 backlog review at 6339f742. MarkdownMath.test.tsx covers the delimiters, prices, code, bad TeX and the limits. MarkdownMathLoad.test.tsx covers the load on demand. docs/changes/TASK-250.md exists. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Markdown renders LaTeX maths with a library that loads on demand. Tests with the real library prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
