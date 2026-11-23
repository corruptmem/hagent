---
id: TASK-48
title: >-
  Collapse tool results early within a turn to keep the context small and
  cacheable
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 20:36'
updated_date: '2026-11-23 11:46'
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
- [x] #5 A test with a fake provider shows a large drop in sent and cache-written tokens for a multi-step turn, and that the model can still re-read a collapsed result through workspace.read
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

Review round 1 fixes:
- MUST-FIX 1 (OpenRouter to Anthropic): providers/breakpoints.py adds OpenRouterChatModel. While the runner sets collapse_keep (a ContextVar with the keep count), it maps the messages without openrouter_cache_messages and puts the moving breakpoint on the last user or tool message before the assistant message that called the oldest result still in full. The tools, instructions and history breakpoints stay (at most 4). A step of LOOKBACK_SAFE_BLOCKS or more blocks also keeps the previous breakpoint (Bedrock lookback). Requests without tool results and Gemini routes keep the Pydantic AI placement. pydantic-ai-slim is pinned to >=2.68,<2.69 because the override uses private methods.
- 2 (OpenAI Responses): Pydantic AI sends function_call_output as a string with no breakpoint; the explicit breakpoints are after the instructions and after the history, plus the implicit one of OpenAI. The SDK types allow prompt_cache_breakpoint on input_text in the list form of the output, but no source says whether OpenAI matches only at breakpoints or whether the mark or the list form changes the cache key. Conservative choice: no change to the OpenAI wire shape; documented in design 13.6. The meter records cache_read_tokens and cache_write_tokens per request (test_meter_records_cache_reads_and_writes_per_request, both providers). Pydantic AI records prompt_cache_diagnostics in provider_details for a live check.
- 3: tests/test_collapse_wire.py runs the real adapters (ProvidersComponent.chat_model, fake HTTP). Anthropic form: request n+1 repeats the bytes of request n up to the last breakpoint of request n, a breakpoint of n+1 reaches it within the lookback, the newest full result is after the last breakpoint, at most 4 breakpoints, also with a 1h lifetime; wide steps keep the previous breakpoint; without collapse the end breakpoint stays. OpenAI form: each request repeats the items of the previous one up to its newest result.
- Cost simulation with breakpoint-only matching (test_collapse.py, anthropic_cache, weights read 0.1, write 1.25, uncached 1), results of about 3,700 characters:
  - 12 steps: off written 44,467, cost 80,774; on with end breakpoint written 101,101, cost 127,911; on with moving breakpoint written 10,721, cost 62,843.
  - 80 steps: off written 292,871, cost 1,525,808; on with end breakpoint written 3,009,121, cost 3,771,633 (+147%); on with moving breakpoint written 69,201, cost 653,158 (-57%).
  So AC5 now holds for Anthropic: sent and cache-written tokens fall. With any-prefix matching (older OpenAI model), writes still rise by about 20 percent while reads fall by 76 percent.
- 4: keep_full is capped at 1 to 5; help text and docs say a larger value sends and writes more.

Review round 2 fixes:
- MUST-FIX: the runner skips the collapse when collapse_unverified (providers/breakpoints.py) names a reason for the turn model: the openai_ttl form (cache table form on MeteredModel.cache_form, or the profile flag openai_supports_prompt_cache_breakpoints; direct OpenAI and OpenRouter openai/ routes), or an OpenRouter route with cache_control but without trailing breakpoints (Gemini). It logs this once per agent at info. Anthropic (OpenRouterChatModel), openai_retention and routes without breakpoints (for example deepseek) collapse.
- New definition field tool_results.collapse_unverified_providers (default false) forces the collapse for a live check; form checkbox, help text, docs/api.md and design 13.6.
- Tests: test_openai_ttl_form_skips_the_collapse_unless_forced (full history unchanged, each request extends the last; forced: collapsed), test_skipped_collapse_is_logged_once_per_agent, test_unverified_cache_forms_of_the_provider_models (six real provider models).
- Optional items: a pin comment in app/pyproject.toml; a wire test with a tool retry. The retry test found a mismatch: the wire breakpoint counted a retry prompt as a tool message, the collapse did not. A retry prompt of a tool call now counts as one of the newest results in the collapse too (it never collapses).
- Checks after git merge impl2 (0.3.9): lint, typecheck, typecheck-integration, test-integration (43 + 10), frontend (342) pass; pytest in 6 foreground parts over all 69 files: 2,132 passed, 4 skipped.

Independent review (two rounds): Anthropic breakpoint must-fix fixed and verified correct; OpenAI openai_ttl and OpenRouter routes without trailing breakpoints are gated (collapse skipped and logged) until a live check, with tool_results.collapse_unverified_providers to force it; retry mismatch found by a new wire test and fixed. Merged into impl2 (fast-forward to a390f4a, whose checks passed: app 2132, frontend 342). smoke-app passed. No migration. Released in app 0.3.10.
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
Added the early collapse of tool results inside a turn (turns/collapse.py) and a moving Anthropic cache breakpoint for collapsed turns (providers/breakpoints.py, OpenRouterChatModel). The first request after a result carries it in full; later requests carry a fixed, deterministic compact form, written back to the run history once. The conversation breakpoint sits on the last message already in its final form, so the next request reads the cache entry back. The trace, memory.read_turn and the agent history keep the full results. Definition fields tool_results.collapse (on) and tool_results.keep_full (1, max 5). Verified with app/tests/test_collapse.py, app/tests/test_collapse_wire.py and mise run check. Simulated 80-step turn on Anthropic: cache writes 292,871 to 69,201 characters, weighted input cost -57 percent. OpenAI function_call_output breakpoints are not sent (uncertain cache key); a live check should confirm OpenAI reuse.
<!-- SECTION:FINAL_SUMMARY:END -->
