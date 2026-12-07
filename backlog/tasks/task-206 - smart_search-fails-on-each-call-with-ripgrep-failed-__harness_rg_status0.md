---
id: TASK-206
title: 'smart_search fails on each call with ''ripgrep failed: __harness_rg_status=0'''
status: To Do
assignee: []
created_date: '2026-12-07 17:27'
labels:
  - bug
  - tools
dependencies: []
priority: high
ordinal: 249000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live tool statistics (2026-12-07): all 76 smart_search calls of code agents since 2026-12-04 failed (194 calls, 77% failed overall). The result is {"error":"ripgrep failed: <hagent_data source=\"stderr\">__harness_rg_status=0\n</hagent_data>"}. The harness SmartSearch runs ripgrep through the sandbox workspace backend; the status marker that the harness expects ends up on stderr (or is framed), so a successful search reads as a failure. smart_search must work: find code by a natural-language query in the agent tree.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 smart_search returns ranked results for a natural-language query on a real repository tree through the production sandbox backend (RepoWorkspace / run path), with a test that fails on the current code
- [ ] #2 No match, a bad directory and a ripgrep error each give a clear result, not a false failure
- [ ] #3 Other harness tools that use the same rg/status path (search_files, grep_tool_result, find_files) are checked for the same bug
- [ ] #4 Live check after deploy: smart_search calls of code agents succeed
<!-- AC:END -->
