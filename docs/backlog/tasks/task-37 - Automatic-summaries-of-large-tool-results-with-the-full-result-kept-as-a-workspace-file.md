---
id: TASK-37
title: >-
  Automatic summaries of large tool results, with the full result kept as a
  workspace file
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 03:29'
updated_date: '2026-11-22 04:49'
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
- [x] #1 A tool result larger than the threshold goes to a workspace file in full, and the model receives a summary with the file path, size and structure
- [x] #2 The summary model writes the summary with fixed data-not-instructions rules; if the call fails or the budget does not allow it, a structural summary without a model call is used
- [x] #3 A definition setting turns automatic summaries off for an agent and sets the threshold, with a settings default; help text explains both
- [x] #4 A tool call can ask for the full result (up to the hard limit) or for a file only, and the runtime follows it
- [x] #5 Summary calls count against the agent budget and appear in the trace and cost records with their own purpose; the trace shows the full result, the summary and the file
- [x] #6 A file written this way follows the workspace quota; when the quota is full the runtime falls back to the cut result and says so; docs/design.md and docs/api.md describe the behaviour; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New module turns/tool_results.py: ToolResultLimits, a subclass of the harness ToolOutputLimits. One harness band set per result mode, each a Summarize action with a custom summarize function and a Truncate fallback at the hard limit (tool_result_max_chars). A ContextVar carries the tool call ID and mode from after_tool_execute to the function. get_toolset returns None: read_tool_result bypasses the executor scope check, so the model reads files with workspace.read. workspace.read has a Truncate-only per_tool band, so a read of a result file is never summarised again.
2. The file: AgentWorkspace.write_bytes (quota and path rules) under tool-results/<turn ID>/<call>.json, indented JSON. Quota full or no workspace: cut result with a note that says why.
3. The summary: the summary model (models.summary, else chat) through model_for with current_purpose 'tool_summary' (meter: budget and cost record). Fixed rules in the instructions, payload between a random boundary, capped input, clipped output. The runtime writes the header (path, size, structure) itself. Any failure (budget, provider, other) gives a structural summary (shape, keys, first and last items) without a model call.
4. Modes: reserved optional argument result_mode (auto, full, file) on every model tool; the runner strips it before executor.execute. full = pass through up to the hard limit, above it file plus head/tail up to the hard limit. file = file plus header and a short preview, no model call. Every path stays at or below the hard limit.
5. Definition tool_results.summaries (default true) and tool_results.threshold_chars (null = setting tool_result_threshold_chars, default 4000); the runtime clamps to the hard limit. Summaries off = full mode for every call.
6. Trace: tool call record keeps the full result; compaction kind tool_result_cut (no migration) holds action, file, size, mode, summary source, model, tokens and error, with the summary text. The provider call with purpose tool_summary shows the cost in the trace.
7. Frontend: definition form and settings fields with help text, fixtures. Docs: design.md and api.md.
8. Tests: data-not-instructions prompt, quota full fallback, budget refused fallback, trace content, modes, hard limit never exceeded, reserved name collision, out-of-scope (path) file never written outside the workspace folder.

Review-37 fixes: M1 escape and clip keys in the runtime header. M2 summary runs add their usage to the turn usage (they count toward budget.max_tokens), a pre-check falls back to the structural summary when the turn has no room, and max_tokens caps the summary output. M3 retention for tool-results/: delete turn folders older than tool_results.retention_days (setting tool_result_retention_days, default 7) and keep the folder within a share of the quota (turns option tool_result_quota_share, default 0.25) before each write. L1 summary between random marker lines. L2 stored arguments equal executed arguments; result_mode only on plain object schemas. L3 hash of the raw call ID in the file name. L4 parse once, in a thread above 1 MB. L5 ASCII-only result file. L6 error results keep ok and error.code in the header and get no summary call.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead): use pydantic-ai-harness ToolOutputLimits (tool_output_limits: Band, Spill, Summarize, Truncate, per_tool, read_tool_result, OverflowStore). It already spills full results to a workspace store and has a Summarize action that uses a model. The wanted default is both: full result spilled to the agent workspace and a model summary with the handle. Use a custom summarize function or store over the harness pieces, not a parallel implementation. The definition setting maps to the bands (off = passthrough below the hard limit).

Implementation (turns/tool_results.py, runner.py):
- ToolResultLimits is a Pydantic AI capability. It holds one harness ToolOutputLimits for each action (summary, preview, file). Each has one band with a Summarize action. Its custom summarize function (ResultReducer.reduce) writes the file and builds the text. A Truncate at the hard limit (tool_result_max_chars) is the fallback. A ContextVar carries the tool call ID and the result mode from after_tool_execute to the function. A test proves that parallel tool calls get their own file and summary.
- The file goes through AgentWorkspace.write_bytes, so the quota and the path rules of task-35 apply. Path: tool-results/<turn ID>/<tool>-<sanitised call ID>.json, indented JSON. The harness WorkspaceStore and the pydantic_ai Workspace object are not used, because they skip the quota and the path confinement.
- read_tool_result is not registered. It does not go through the tool executor (no scope check, no audit), and it can return 50,000 characters, which passes the hard limit. The model reads files with workspace.read. A workspace.read result has a Truncate-only band, so it is never summarised again. The header gives max_bytes = (hard limit - 500) / 2, so that a page with JSON escaping stays inside the hard limit (test: paging loses no data).
- Summary: model_for(models.summary_model) with current_purpose tool_summary, so the meter checks the agent budget and writes the cost record. Rules in the instructions, the result between two lines with a random marker, input capped (tool_summary_input_chars 60,000), output clipped (tool_summary_max_chars 2,000), no tools. The runtime writes the header (path, size, structure). Any exception gives a structural summary.
- Per-call override: the reserved optional argument result_mode (auto, full, file) on every model tool. The runner removes it before executor.execute, and records it with the arguments. A test checks that no hagent tool uses the name. Every mode stays at or below the hard limit (parametrised test).
- Summaries off = full mode for every call. The threshold comes from the definition, else the setting (default 4,000). The hard limit caps it.
- A test invocation writes no file. The model gets the summary or preview without a path.

Decisions:
- The trace reuses the compaction kind tool_result_cut with detail.action. No migration was necessary.
- An agent with the workspace tool group off still gets the file (its own private folder, inside the quota). The header says that it cannot read the file. A person can open it in the Workspace tab.
- Known cost: result_mode adds about 50 tokens to each tool definition.

Validation: mise run check passes (app 1572, frontend 200, integration 53). app/tests/test_tool_results.py has 40 tests.

Review-37 fixes (d3dd3a9, 6d918c7):
- M1: the header quotes each data key with json.dumps (ASCII, no control characters) and clips it to 40 characters. Test: an injected key with a line break stays inside one quoted item, and the read hint is still at the end of the header.
- M2: chosen approach: count AND cap. The summary run gets the turn RunUsage (usage=ctx.usage), so its tokens count toward budget.max_tokens. Before the call, the runtime estimates the tokens; without room it uses the structural summary (summary_error token_limit). The model setting max_tokens = tool_summary_max_chars / 3 + 200 caps the output. Tests: budget.max_tokens 1000 gives no summary call; max_tokens reaches the model; model_summary adds its usage to the given RunUsage.
- M3: retention before each write. It deletes result folders of other turns older than tool_results.retention_days (definition) or tool_result_retention_days (setting, default 7), then the oldest folders until the result files fit in tool_result_quota_share of the quota (turns option, default 0.25). A larger file is not written (result_share). Other workspace files are never deleted. Form and settings fields have help text. Tests: old folder deleted, share enforced, file over the share refused, definition before setting.
- L1: the summary is between two lines with a random SUMMARY- marker that the header names. Test with a forged runtime block in the summary.
- L2: the tool call record stores the executed arguments; the compaction detail holds the mode. result_mode is added only to plain object schemas (no oneOf, anyOf, allOf, not, $ref, if).
- L3: the file name has the first 8 hex digits of SHA-256 of the raw call ID. Test: a:1 and a/1 give two files.
- L4: one parse per result; parsing and encoding run in asyncio.to_thread above 1,000,000 characters. Test counts the parses and checks the thread.
- L5: the result file is ASCII JSON, so a page never splits a character and the read envelope is at most twice the page. Test pages control and multibyte text with the hinted size: no cut, no U+FFFD, contiguous.
- L6: ok:false results get no summary call; the header keeps the error code. Test.
- N4: design 13.6 now states that large results go to the summary model provider. N5 (record failure after recorded=True) left as is.
Validation: mise run check passes (app 1604, frontend 200, integration 53); test_tool_results.py has 52 tests.

Lead review: merged into impl2 (23faa25, fixes e510a5c). Security review: 0 high, 3 medium, 6 low, 5 notes; all medium and low fixed with tests. mise run check passes on impl2: 1604 app, 53 integration, 200 frontend tests.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 04:30
---
Follow-up proposal (not created): retention for tool-results/. Nothing prunes the folder. An agent that automations call often will fill its workspace quota. After that, each large result falls back to the cut result. Option: delete result files older than N days, or of turns outside the current epoch, at start and after each turn.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A tool result larger than the threshold now goes in full to tool-results/<turn ID>/ in the agent workspace. The model receives a header that the runtime writes (path, size, structure) and a summary from the summary model. If the summary call fails or the budget refuses it, a structural summary replaces it. The result_mode argument (auto, full, file) changes this for one call. No path passes the hard limit. When the quota is full, the model gets a cut result with the reason. The definition has tool_results.summaries and threshold_chars, and the setting tool_result_threshold_chars is the default. The UI has both fields with help text. Docs: design 13.6, api.md 'Large tool results'. The implementation uses harness ToolOutputLimits bands with a custom summarize function, and does not register read_tool_result. Evidence: app/tests/test_tool_results.py (40 tests: file and summary, data-not-instructions prompt, budget and provider failures, meter cost record with purpose tool_summary and invocation ID, modes, hard limit, quota full, no workspace, dry run, paging, parallel calls, path confinement); mise run check passes. Open: retention of result files (comment).
<!-- SECTION:FINAL_SUMMARY:END -->
