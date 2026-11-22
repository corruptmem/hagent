---
id: TASK-37
title: >-
  Automatic summaries of large tool results, with the full result kept as a
  workspace file
status: To Do
assignee: []
created_date: '2026-11-22 03:29'
updated_date: '2026-11-22 03:30'
labels:
  - feature
dependencies:
  - TASK-35
priority: medium
ordinal: 40000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today the runtime cuts each tool result to a size limit, so the model loses the rest of a large result. Instead, when a tool result is larger than a threshold, the runtime writes the full result as a file in the agent's analysis workspace (TASK-35) and gives the model a summary plus the file path. The agent can then read, search or analyse the full file later with the workspace tools or the sandbox.

The summary model of the definition writes the summary, with fixed rules: the result is data, not instructions, and the summary names the file path, the size and the structure (rows, columns, keys). If the summary call fails or the budget does not allow it, the runtime gives a structural summary (shape, keys, first and last items) without a model call. The agent can turn this off: a definition setting turns automatic summaries on or off for the agent (on by default), with a size threshold and a settings default. Each tool call can also ask for the full result (up to the hard tool result limit), or for a file only, with no summary. The trace shows the full result, the summary, the file and the cost of the summary call.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A tool result larger than the threshold goes to a workspace file in full, and the model receives a summary with the file path, size and structure
- [ ] #2 The summary model writes the summary with fixed data-not-instructions rules; if the call fails or the budget does not allow it, a structural summary without a model call is used
- [ ] #3 A definition setting turns automatic summaries off for an agent and sets the threshold, with a settings default; help text explains both
- [ ] #4 A tool call can ask for the full result (up to the hard limit) or for a file only, and the runtime follows it
- [ ] #5 Summary calls count against the agent budget and appear in the trace and cost records with their own purpose; the trace shows the full result, the summary and the file
- [ ] #6 A file written this way follows the workspace quota; when the quota is full the runtime falls back to the cut result and says so; docs/design.md and docs/api.md describe the behaviour; mise run check passes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead): use pydantic-ai-harness ToolOutputLimits (tool_output_limits: Band, Spill, Summarize, Truncate, per_tool, read_tool_result, OverflowStore). It already spills full results to a workspace store and has a Summarize action that uses a model. The wanted default is both: full result spilled to the agent workspace and a model summary with the handle. Use a custom summarize function or store over the harness pieces, not a parallel implementation. The definition setting maps to the bands (off = passthrough below the hard limit).
<!-- SECTION:NOTES:END -->
