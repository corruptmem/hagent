---
id: TASK-173
title: 'Large tool results: spill to a per-agent store, and CodeMode for filtering'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 03:04'
updated_date: '2026-12-06 13:02'
labels:
  - code-agents
  - cost
dependencies: []
priority: high
ordinal: 216000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code agents truncate tool results at 8,000 characters (ToolOutputLimits Truncate only), so a large result is either cut or re-fetched. The harness ToolOutputLimits Spill action stores the full result and gives the model a preview plus read_tool_result and grep_tool_result; WorkLog (TASK-167) records the full result before the reduction. CodeMode (run_code) lets the model call the core tools from code and return only what it needs, but in 194 turns since 2 Dec it ran 4 times (Climate Fusion only) against 521 read_file, 173 logs__invocations and 53 ha__get_state direct calls. Depends on TASK-167.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Results above a size band spill to a hagent OverflowStore: one folder per agent in the app data area, outside the agent git repo, removed after the turn or a short retention; the agent shell and file tools cannot write it.
- [x] #2 read_tool_result and grep_tool_result are visible when a band can spill, and a test proves each reads only its own agent's spilled results (scope rule).
- [x] #3 read_file keeps its own cap and plain truncation (no spill), and the work log tools stay exempt; per_tool bands say so.
- [x] #4 CodeMode guidance: the run_code description and the instructions say, in general terms, to use run_code to call the tools and return only the fields, rows or aggregates needed when a result would be large or when several calls feed one answer (for example history, logs, entity lists); the guidance names the cost reason. run_code is in the eager tool set.
- [x] #5 Measured before and after on a test turn: a large ha__get_history or logs call through run_code or spill puts at most the preview or the computed answer into the context; tests cover spill, the store scope, the per_tool rules and the guidance text.
- [x] #6 docs/design.md, docs/api.md and the help texts match; a changelog fragment exists.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Store: code/spill_store.py makes a LocalFileOverflowStore per turn under <data>/tool-output/<agent>/<run>, checks the path segments, removes the turn folder at turn end and prunes stale folders at turn start.
2. capabilities.output_limits(store=...): one Spill band at TOOL_RESULT_CHARS (Truncate fallback), per_tool read_file Truncate and work log Passthrough, json_lines serializer; without a store the old Truncate-only set stays (helper agent, tests).
3. HagentOutputLimits: pass through nested run_code calls (context marker set by DirectCodeMode), parse a JSON string result before a spill so the spill pages by line.
4. read_tool_result and grep_tool_result stay out of the tool search when a band can spill.
5. CodeMode guidance: CODE_MODE_GUIDANCE instructions and a run_code description addendum; SPILL_GUIDANCE for the read tools and the store lifetime.
6. Wire ConversationParts.spill_root from the app data dir in component.py; clear in a finally after the turn run.
7. Tests: spill, store scope, per_tool, nested pass-through, guidance, eager set; measure before/after with a FunctionModel turn.
8. docs/design.md, help texts, work_log comment, changes/TASK-173.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: code/spill_store.py (LocalFileOverflowStore per turn at <data>/tool-output/<agent>/<run>, clear at turn end, prune after 6 h), HagentOutputLimits (Spill band at 8,000 with Truncate fallback, per_tool read_file Truncate and work log Passthrough, json_lines for JSON text, nested run_code calls pass through), CodeModeHints and CODE_MODE_TOOL_NOTE, spill tools kept out of the tool search. Found: nested run_code calls ran through the ToolOutputLimits hook, so code got cut text; fixed. Measured on a 400-row test history (38,025 chars): before 8,000, spill preview 2,303, run_code count 30. Tests: tests/test_code_spill.py (27), touched suites 506 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Spill band to a per-turn store with read/grep tools capped at one page; run_code nested calls get full results (mark keyed by run); CodeMode guidance; backups exclude the store. Test history: 38,025 chars full, 8,000 before, 2,303 spill preview, 30 via run_code.
<!-- SECTION:FINAL_SUMMARY:END -->
