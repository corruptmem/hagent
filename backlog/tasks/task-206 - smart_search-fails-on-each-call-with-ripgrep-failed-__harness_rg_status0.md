---
id: TASK-206
title: 'smart_search fails on each call with ''ripgrep failed: __harness_rg_status=0'''
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 17:27'
updated_date: '2026-12-08 16:55'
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
- [x] #4 Live check after deploy: smart_search calls of code agents succeed
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce through the production stack: ConversationRunner, RepoWorkspace, real TestRunner on a real bwrap sandbox, SmartSearch with a function-model judge.
2. Root cause: TestRunner.command frames the stdout and the stderr (hagent_data) and appends app notes for every caller of the turn workspace run(). The harness rg helper reads its status from the last stderr line.
3. Fix: a raw mode of TestRunner.command (no frame, no note, no channel) for the run workspace; Shell gets its own framed workspace through GatedToolset. Map TestRunError of a raw run to WorkspaceError, so a run past the limit fails the call, not the turn.
4. Tests: end-to-end turn tests (match, no match, bad directory, bad glob, run limit) and runner tests one layer down without bwrap.
5. Check search_files, find_files and grep_tool_result for the same path.
6. Docs, changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reproduced with app/tests/test_code_smart_search.py on the unfixed code: smart_search returned 'ripgrep failed: <hagent_data source="stderr">__harness_rg_status=0 </hagent_data>', the live string. Cause: fa31d5fd (2026-12-01, release 0.5.12) framed the output of each turn-workspace command. Fixed with a raw runner for the run workspace and a framed workspace for Shell only. search_files and find_files run on RepoFiles (no run method), and grep_tool_result reads the LocalFileOverflowStore: neither uses the rg status path.

Round 2 (2cbb946b): a raw run at a sandbox limit other than wall_time raises WorkspaceError with the limit name; at the output limit the message asks for a smaller directory. Raw runs have an output limit of 1 MiB (RAW_OUTPUT_KB): measured paths average 30 to 70 bytes, so 10,000 entries need up to about 0.7 MiB. The turn workspace maps StoreError and ToolUnavailableError to WorkspaceError with the code.

2026-12-08 backlog review: live check on 0.5.65: 63 code turns since 2026-12-07 19:15 UTC made 4 smart_search calls. All 4 returned results; none had 'ripgrep failed'.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Fixed the framed output of the turn workspace that broke the ripgrep status of smart_search. Verified by test_code_smart_search.py and by 4 successful live smart_search calls after the deploy.
<!-- SECTION:FINAL_SUMMARY:END -->
