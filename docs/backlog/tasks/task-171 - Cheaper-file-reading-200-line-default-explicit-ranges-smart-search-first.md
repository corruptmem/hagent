---
id: TASK-171
title: 'Cheaper file reading: 200-line default, explicit ranges, smart search first'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 02:51'
updated_date: '2026-12-06 13:02'
labels:
  - code-agents
  - cost
dependencies: []
priority: high
ordinal: 214000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
In 194 turns, read_file returned at least 1.07M characters (83 % Python, src 53 %, tests 28 %); about half of the reads give no range. smart_search is cheap (12,800 luna calls, 0.59 USD) but the agents call it 28 times against 521 reads and 158 search_files calls. The operator wants a 200-line default and wants the agents to prefer explicit offset/limit and smart_search.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 read_file without a limit returns at most 200 lines, with a header that gives the line range and the total line count and says how to read more (offset/limit); an explicit limit still works up to the current caps.
- [x] #2 An outline tool (or read_file mode) returns the classes, functions and methods of a Python file with line ranges (ast), so the agent can read only the part it needs; other file types fall back to a line count and the head.
- [x] #3 Tool descriptions and the instructions say, in general terms: search before you read (smart_search for 'where is X handled', search_files for exact text or all occurrences), outline before you read a large file, and read with offset/limit; the eager tool set includes smart_search.
- [x] #4 search_files stays (exact and complete matches for renames and all call sites); its description says when to use it instead of smart_search.
- [x] #5 Tests cover the default cap, the header, the outline and the descriptions; docs and help match; a changelog fragment exists.
- [x] #6 The minimum history size for an agent-requested compaction (compact_context, ON_REQUEST_COMPACTION_FRACTION in code/context.py) drops from 0.4 to 0.2 of the effective limit (about 52k tokens on a 260k limit); the automatic compaction stays at 0.8; docs, help and the refusal text match, with a test.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. repo_tools: a FileReads wrapper inside GatedFileSystem. read_file with no limit gets limit 200 (DEFAULT_READ_LINES); explicit limit keeps the harness cap (max_read_lines 2000, MAX_READ_CHARS). Rewrite the harness header to give the shown line range and the total, and the continuation hint to name offset/limit. Override the read_file and search_files descriptions (search_files: exact text, all matches, renames; smart_search for behaviour).
2. New tool file_outline(path) behind the gate (executor tool tree.file_outline, read-only, scope check of _TreeTool): Python via ast (classes, functions, methods with line ranges); other files: line count and head. Add to EAGER_TOOLS (append, no reorder).
3. FILE_READING_GUIDANCE constant in capabilities.py, added as Guidance with the file tools: search before read, outline before a large read, read with offset/limit.
4. context.py ON_REQUEST_COMPACTION_FRACTION 0.4 -> 0.2; docs (design-code-first), help.ts, test.
5. Tests: default cap, header, explicit limit, outline (py, other, out of scope never reaches another tree), descriptions, compaction fraction. Docs design-code-first + api if needed, changelog fragment changes/TASK-171.md.
6. Measure chars of a default read before/after on the repo's own Python files; report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch file-reads: FileReads wrapper (repo_tools.py) gives read_file a 200-line default, a header with the lines shown and the total, and new read_file/search_files descriptions (limit parameter text too). New tool file_outline (code/outline.py, executor tool tree.file_outline, eager). FILE_READING_GUIDANCE added with the file tools. ON_REQUEST_COMPACTION_FRACTION 0.2. Measured: on the 310 app Python files over 200 lines, a default read already stopped at the 7,500-char cap after a median 168 lines; the 200-line cap binds on 5 files only (saving 0.0 % of default-read chars). The saving must come from outline and offset/limit use. Tests in test_code_files.py and test_code_context.py.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
read_file 200-line default with range header, file_outline tool, search-first guidance, compact_context minimum 0.2. Measured: the 7,500-char cap binds first, so the default alone saves ~0%; operator decision pending on a 100-line default.
<!-- SECTION:FINAL_SUMMARY:END -->
