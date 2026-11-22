---
id: TASK-48
title: >-
  Collapse tool results early within a turn to keep the context small and
  cacheable
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 20:36'
updated_date: '2026-11-22 21:13'
labels:
  - feature
dependencies: []
priority: high
ordinal: 51000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A long agent turn (a review can make 60-90 model requests) re-sends every earlier tool result on every request, so the context grows to tens of thousands of tokens and every new part is written to the provider prompt cache, which is the largest cost of a review. Collapse each tool result once and early: the request right after a result arrives carries it in full; from the next request on, the result is replaced for good by a compact form (tool name, arguments in short, a one-line summary or the existing large-result summary, and the workspace file path of the full result when there is one). A result collapses once and never changes again, so the earlier part of the conversation stays byte-identical and the prompt cache prefix keeps hitting. This is generic for every agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Within one turn, each tool result is sent in full on the first model request after it arrives and in a fixed compact form on every later request; a collapsed result never changes again (test: the message history sent on request n is a byte-identical prefix of request n+1, apart from the newest step)
- [x] #2 The compact form keeps what the model needs to continue: tool name, a short form of the arguments, ok or error code, a short summary (the large-result summary when one exists, otherwise a bounded head of the result), and the workspace path of the full result so the agent can re-read it with workspace.read; results without a workspace file get a bounded head
- [x] #3 Configurable in the definition (on by default, with a setting for how many of the newest results stay in full, default 1) and documented with help text; off restores today's behaviour
- [x] #4 The turn trace and memory.read_turn still show the full results; only the provider request is compacted; compaction across turns (history epochs) is unchanged
- [ ] #5 A test with a fake provider shows a large drop in sent and cache-written tokens for a multi-step turn, and that the model can still re-read a collapsed result through workspace.read
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: add tool_results.collapse (default true) and tool_results.keep_full (default 1, 1 to 50). Update the defaults fixture, types.ts, DefinitionForm, help.ts, docs/api.md and docs/design.md.
2. New module turns/collapse.py: a per-turn ledger (tool_call_id -> original text, compact text) and a ToolResultCollapse capability. Its before_model_request replaces each tool result outside the newest N results (and never in the newest request) with a compact form, once. It writes the result back to the run history (like ClearToolResults), so the compact form never changes and TieredCompaction measures the compacted size. It builds new message objects and never mutates parts in place.
3. The compact form is a pure function of the tool name, the sorted short arguments, ok or the error code, the result size, the workspace path with the read hint, and the summary block that the reducer recorded (same marker), else a bounded head. A result whose compact form is not shorter stays as it is.
4. ResultReducer records per call the path, the summary block and the error code for the ledger.
5. Runner: put the capability ahead of TieredCompaction when collapse is on. In _finish, restore the full results into a copy of the messages for messages_json, so the trace keeps full results. turn_tool_calls (read_turn) is unchanged.
6. Tests: fake provider records request bodies; prefix property with N=1; collapse slot is stable; off restores today's behaviour; parallel calls stay full on their first request; trace keeps full results; re-read through workspace.read; simulated prefix cache reports sent, read and written tokens.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- turns/collapse.py: ToolResultCollapse capability and CollapseLedger. before_model_request collapses each due result once and writes the compact form back to the run history (as ClearToolResults does). So the form stays fixed and TieredCompaction measures the compacted context. It builds new message and part objects and never changes a part in place.
- Rule: the results of the newest request always stay in full. Older results outside the newest keep_full collapse for good.
- The compact form is a pure function of the result text, the sorted short arguments and the ReducedResult that the reducer records (path, summary block with its marker, head, error code). It makes no new random value.
- The runner restores the full results into a copy of the messages for messages_json. turn_tool_calls is unchanged.
- Definition: tool_results.collapse (default true) and tool_results.keep_full (default 1, 1 to 50). Form controls, help text, types, fixture, docs/api.md and docs/design.md 13.1 and 13.6 updated. No migration.

Decisions for review:
- The trace records the collapse as kind in_turn with detail.strategy collapse. The database CHECK constraint allows no new kind without a migration. Clear records now carry strategy clear too.
- A summarised large result keeps its text: its compact form is not shorter, so it stays byte-identical. A result whose compact form is not shorter never changes.
- Framework ToolReturnPart subclasses (tool search, capability loads) never collapse.
- A parallel batch stays in full for one request, also when it is larger than keep_full.
- With keep_full above 1, each result still collapses once, but the strict prefix property holds only for keep_full 1.
- The compact form says only the start is kept. It does not tell the model to call the tool again, because a write tool can have side effects.
- Cache markers: the collapse touches only plain ToolReturnParts. The CachePoint in the first user prompt (has_cache_markers) is never touched. The app sets no prompt_cache_key from messages (grep finds none).
- WarnOnCacheBusts compares cache reads with the established prefix (max of read plus write). A newest step of 2,000 tokens or more and over 5 percent of the prefix (a large parallel batch, or a preview with summaries off) can log one warning when it collapses. Summarised results and results below the threshold stay far below that.

Evidence (app/tests/test_collapse.py, 16 tests, all pass; mise run check passes after git merge impl2):
- AC1: test_each_request_is_a_byte_identical_prefix_of_the_next, test_each_result_goes_in_full_to_the_next_request, test_parallel_results_stay_in_full_on_their_first_request, test_keep_full_keeps_more_results_and_each_collapses_once.
- AC2: test_compact_form_keeps_tool_arguments_status_and_head, test_compact_form_of_a_failed_call_keeps_its_error_code, test_short_failed_call_stays_as_it_is, test_large_result_collapses_to_its_file_and_can_be_read_again, test_compact_form_is_deterministic_and_bounded.
- AC3: test_collapse_off_restores_todays_behaviour; frontend npm run check (form control and help text tests) passes; fixture test passes.
- AC4: test_trace_and_read_turn_keep_the_full_results, test_history_entry_is_the_same_with_and_without_collapse, test_restore_keeps_a_cleared_placeholder.

AC5 open: the fake provider and a simulated prefix cache (the common prefix with the previous request counts as read, the rest as written) give these numbers, results of about 3,500 characters:
- 12 steps: sent 296,377 to 118,429 characters; read 251,910 to 65,424; written 44,467 to 53,005; input tokens 56,199 to 19,038.
- 80 steps: sent 11,890,071 to 3,206,241; read 11,597,200 to 2,851,996; written 292,871 to 354,245; input tokens 2,302,749 to 521,184.
- 120 steps (measured once, not kept as a test): written 455,023 to 532,977.
Sent and read tokens fall by 60 to 75 percent. Cache writes rise by about 20 percent: each result is written once in full and once more in its compact form. This is inherent when the first request after a result must carry it in full. At 0.1 times for reads and 1.25 times for writes, the input cost of the 80-step turn falls by about half. The re-read half of AC5 passes (test_large_result_collapses_to_its_file_and_can_be_read_again). The write half is contradicted, so AC5 stays unchecked for the lead to decide.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 21:13
---
Proposed follow-ups (not created): (1) a dedicated compaction kind tool_result_collapse with migration 1190, in place of in_turn plus strategy; (2) write collapsed small results to a workspace file, so the agent can re-read them instead of calling the tool again; (3) disable the keep_full control in the form when collapse is off; (4) decide on AC5: cache writes rise by about 20 percent by design (see notes).
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the early collapse of tool results inside a turn (turns/collapse.py). The first request after a result carries it in full; later requests carry a fixed, deterministic compact form (tool, short arguments, ok or error code, size, result file with read hint, summary block or bounded head). The form is written back to the run history once, so the earlier part of each request stays byte-identical and the prompt cache prefix keeps hitting. The trace, memory.read_turn and the agent history keep the full results. New definition fields tool_results.collapse (on) and tool_results.keep_full (1) with form controls and help text. Verified with app/tests/test_collapse.py (16 tests) and mise run check. AC5 is open: sent tokens fall by 60 to 75 percent, but simulated cache writes rise by about 20 percent.
<!-- SECTION:FINAL_SUMMARY:END -->
