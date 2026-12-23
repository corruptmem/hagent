---
id: TASK-101
title: Inspect trace route refuses conversation turn IDs
status: Done
assignee:
  - '@claude'
created_date: '2026-12-02 00:36'
updated_date: '2026-12-02 01:31'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 144000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
GET api/inspect/invocations/{id} matches only 32 hex characters (inspection/api.py _INVOCATION), so the trace of a conversation turn (id code-<agent>-<turn>, TASK-71) returns 404, although docs/api.md says the trace of a turn is at that route. Found when the provider calls of a timed-out turn could not be read.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The trace route accepts code-<agent ID>-<turn ID> and code-<agent ID>-<turn ID>-cache IDs and returns the provider calls of the turn
- [x] #2 A test covers a conversation turn trace
- [x] #3 Clicking a conversation row in the Invocations view opens the side panel with the turn details (provider calls, tool calls with their code/arguments and results, cost), like other invocations
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: widen the trace route pattern to the three ID forms (32 hex, code-<agent>-<turn>, code-<agent>-<turn>-cache).
2. Back end: a cache compaction run has no invocation row. Build its trace from its provider calls and its cache_compaction repo event, with a link to the compacted turn. 404 when it has no provider call.
3. Front end: one ID check for the three forms in the ?trace= search of both invocation routes, so a conversation row opens the side panel.
4. Front end: reuse Trace/TurnView/TraceCost. Add the start time and duration of each provider call (also of a failed call) and the output tokens of a failed call. Show the compacted turn of a cache run.
5. Tests: API tests for a turn trace, a cache trace and 404 cases; frontend tests for the row click and the call times.
6. docs/api.md and changes/TASK-101.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause: two ID checks took only 32 hex characters. The trace route (inspection/api.py _INVOCATION) gave 404 for code-<agent>-<turn>. The UI router (traceSearch) dropped such a ?trace= value, so the side panel never opened for a conversation row.
Fix:
- Back end: _INVOCATION takes 32 hex | code-<32 hex>-<1..18 digits> with an optional -cache suffix (turn_rows.ID_PATTERN, precompaction.RUN_SUFFIX).
- Back end: a cache compaction run has no invocation row. queries._cache_run_trace builds its trace from its provider calls (filtered by the agent of the ID) and its cache_compaction event, with invocation.compacted_turn. It gives 404 when the run has no call.
- Front end: src/api/invocationId.ts is the single ID check of both ?trace= routes.
- Front end: the panel reuses Trace, TurnView and TraceCost. TraceCost has a Started column (start time and duration). The error line of a failed call shows how long the call ran and the output tokens recorded. Trace links a cache run to its turn. ToolArguments shows multi-line text arguments (code) as plain text.
Limit: the meter records no partial stream size of a failed call, only its usage (usually 0) and its times. The panel shows the duration and the recorded output tokens. A record of the streamed amount needs a meter column and a migration: not in scope, follow-up if wanted.
Tests: test_inspect.py (turn trace via HTTP, cache trace, 404 cases, 8 malformed IDs), test_code_turn_cost.py, test_changelog.py and test_api_doc.py pass. npm run check passes (485 tests), with new tests for the conversation row click, a cache deep link, the call time and error line, the code argument and the cache trace link. Lint and strict mypy are clean.

Follow-up after review:
- A conversation turn trace cuts tool call arguments and results at 2,000 characters. Code over that length came as one escaped JSON text. ToolCallText.FullToolCallText now loads the call from GET api/agents/{id}/conversation/turns/{turn} (and /parts/{index} when that part is cut too). It matches the call by tool_call_id, parses the full arguments and shows code as plain text. The preview stays when the routes fail (for example 409 code_agents_off).
- A cut call of a conversation turn now says '(preview)', not '(cut for the model)'.
- Changes view: an audit row of a conversation turn now links to its trace (shared isInvocationId).
- Cache trace: status error also when the event action is failed. 'Answered by' says cache compaction.
- Tests: test_inspect.py, test_api_doc.py and test_changelog.py pass (50). npm run check passes (487).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Trace route and front-end check accept conversation turn IDs (code-<agent>-<turn>, -cache); conversation rows open the trace panel with provider calls (start, duration, failure details), tool calls with readable code arguments, full arguments on demand, cost. Cache compaction runs get a trace. Follow-up TASK-110 records streamed output of failed calls. Full check after merge: 4127 + 506 frontend passed.
<!-- SECTION:FINAL_SUMMARY:END -->
