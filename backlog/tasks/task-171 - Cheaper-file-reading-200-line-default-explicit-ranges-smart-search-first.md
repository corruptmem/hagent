---
id: TASK-171
title: 'Cheaper file reading: 200-line default, explicit ranges, smart search first'
status: To Do
assignee: []
created_date: '2026-12-06 02:51'
updated_date: '2026-12-06 02:52'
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
- [ ] #1 read_file without a limit returns at most 200 lines, with a header that gives the line range and the total line count and says how to read more (offset/limit); an explicit limit still works up to the current caps.
- [ ] #2 An outline tool (or read_file mode) returns the classes, functions and methods of a Python file with line ranges (ast), so the agent can read only the part it needs; other file types fall back to a line count and the head.
- [ ] #3 Tool descriptions and the instructions say, in general terms: search before you read (smart_search for 'where is X handled', search_files for exact text or all occurrences), outline before you read a large file, and read with offset/limit; the eager tool set includes smart_search.
- [ ] #4 search_files stays (exact and complete matches for renames and all call sites); its description says when to use it instead of smart_search.
- [ ] #5 Tests cover the default cap, the header, the outline and the descriptions; docs and help match; a changelog fragment exists.
- [ ] #6 The minimum history size for an agent-requested compaction (compact_context, ON_REQUEST_COMPACTION_FRACTION in code/context.py) drops from 0.4 to 0.2 of the effective limit (about 52k tokens on a 260k limit); the automatic compaction stays at 0.8; docs, help and the refusal text match, with a test.
<!-- AC:END -->
