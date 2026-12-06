---
id: TASK-173
title: 'Large tool results: spill to a per-agent store, and CodeMode for filtering'
status: To Do
assignee: []
created_date: '2026-12-06 03:04'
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
- [ ] #1 Results above a size band spill to a hagent OverflowStore: one folder per agent in the app data area, outside the agent git repo, removed after the turn or a short retention; the agent shell and file tools cannot write it.
- [ ] #2 read_tool_result and grep_tool_result are visible when a band can spill, and a test proves each reads only its own agent's spilled results (scope rule).
- [ ] #3 read_file keeps its own cap and plain truncation (no spill), and the work log tools stay exempt; per_tool bands say so.
- [ ] #4 CodeMode guidance: the run_code description and the instructions say, in general terms, to use run_code to call the tools and return only the fields, rows or aggregates needed when a result would be large or when several calls feed one answer (for example history, logs, entity lists); the guidance names the cost reason. run_code is in the eager tool set.
- [ ] #5 Measured before and after on a test turn: a large ha__get_history or logs call through run_code or spill puts at most the preview or the computed answer into the context; tests cover spill, the store scope, the per_tool rules and the guidance text.
- [ ] #6 docs/design.md, docs/api.md and the help texts match; a changelog fragment exists.
<!-- AC:END -->
