---
id: TASK-72
title: Code agent chat as a coding-agent transcript
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 23:56'
updated_date: '2026-11-30 09:13'
labels:
  - code-first
  - frontend
dependencies: []
priority: high
ordinal: 111000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-11-29: the chat of a code agent should work like the chat of a coding agent. Show only the messages that reach the conversation, not schedule or event invocations of the code. Each conversation turn shows what woke it, as a labelled user-side message: 'from operator' (a chat message), 'from code invocation <id>' (an error or invalid result, linked to the invocation), 'attention request', 'scheduled wake', 'request decision', 'agent.toml update'. Then the full turn as the model ran it: thinking, each tool call with its arguments and result, background tasks and their completion, compaction markers, sub-agent and workflow runs, and the final reply. Long parts collapse and expand, as in coding agent UIs. A running turn updates live (stream or poll). Source: the conversation history in the tree (.hagent/history, harness FileStepStore, TASK-66.18) plus the code_turns rows; no second copy. Pipeline agents keep their current chat.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The chat of a code agent shows only conversation turns, each with a labelled wake source, and no schedule or event invocations of the code
- [x] #2 Each turn shows thinking, tool calls with arguments and results, background tasks, compaction and the reply, collapsed by default where long, and expandable
- [x] #3 A running turn updates in the chat while it runs
- [x] #4 Pipeline agents keep their current chat, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New module app/src/hagent_app/code/transcript.py: read-only FileStepStore on the brain history folder (history_store + brain.history_root, no prepare, no writes); split each run snapshot by the pydantic-ai run_id of the turn; turn the messages into typed parts (prompt, thinking, text, tool_call with result, background_result, compaction, note, other); cap each text (2000 chars, cut flag); retry once on a missing file; a bad snapshot marks the turn unreadable.
2. Turn rows from code_turns with own SQL (wake, status, error, reply); wake sources from the wake (chat, error/invalid_result with invocation IDs, attention, schedule, request_decision, commit_reminder) plus agent.toml updates from code_repo_events between the cursor of the continued run and the turn cursor. A running turn reads the newest snapshot with include_interrupted and adds started tool calls with no end event.
3. Routes in code/transcript.py, registered by CodeComponent.routes: GET api/agents/{id}/conversation (paged, newest last, pending chat), GET .../conversation/turns/{turn_id}, GET .../conversation/turns/{turn_id}/parts/{index} (full text, capped). 409 code_agents_off, 409 not_code_agent, 404. Secrets redacted as in the chat.
4. UI: CodeTranscript for kind code in Chat.tsx (Composer exported from Thread), wake message, collapsible parts, Markdown reply, poll while running or pending, code_wakes event invalidation. Help text in help.ts. Pipeline chat unchanged.
5. Tests: backend (routes, refusals, paging, missing run, compaction, background, caps, running turn) and vitest (code transcript, pipeline keeps Thread).
6. docs/api.md, docs/design-code-first.md, hagent/CHANGELOG.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: app/src/hagent_app/code/transcript.py (reader and routes GET api/agents/{id}/conversation, .../turns/{turn_id}, .../turns/{turn_id}/parts/{index}), registered by CodeComponent.routes; code.secrets bound in app.py for redaction. The reader opens its own FileStepStore on .hagent/history (history_store), with no prepare, migration or commit; writes are atomic, so a read retries once on a missing file and else marks the turn unreadable. A turn keeps only the messages of its Pydantic AI model run ID: a probe showed that compaction rebuilds older messages with run_id None, so the turn starts after the last message of another model run, and a summary written after the turn start shows as a compaction marker. A running turn reads the newest snapshot with include_interrupted and marks started tool calls with no end event as running. agent.toml updates come from code_repo_events between the cursor of the newest earlier ok run and the turn cursor; the prompt part holds the exact text. Turns with no run in the tree show history=missing with their row (reply, error, sources). Cost left out (TASK-71). UI: screens/chat/Transcript.tsx for kind code (Chat.tsx picks it by kind), api/transcript.ts, code_wakes event invalidates the head page, poll every 2.5 s while running or pending; Composer exported from Thread.tsx, useFillHeight moved to components/ui. Tests: app/tests/test_code_transcript.py (15), frontend Transcript.test.tsx (7, incl. pipeline agent keeps Thread and never reads the conversation). Docs: api.md 'Conversation of a code agent', design-code-first 11.5, CHANGELOG Unreleased. mise run check: lint, mypy, integration and frontend pass; pytest 3764 passed, 1 failed: test_json_schema step budget wall-time assert (1.34 s > 1 s) under load, passes alone, not touched by this branch.

Review fixes: (1) a failed or new turn could show the turn before it, because its snapshot held only older messages. The model run of a turn now comes only from messages not older than the start of its store run, and a turn with no own message is history=empty (test). (2) A provider compaction (CompactionPart in a response with run_id None) shows as a marker when its message is not older than the run start (probe and test). (3) Transcript query keys moved out of 'inspect': invocation events no longer refetch it; code_wakes events and the poll do. Commits squashed into one. Second mise run check: lint, mypy, integration and frontend pass; pytest 3766 passed, 1 failed: test_handlers step budget wall-time assert (1.05 s > 1 s) under load. It and test_json_schema pass alone (76 passed); this branch touches neither.

Review fix round (commit 2ef135a). Source: review findings S1 to S3 and N1 to N11.

- S1: Each text is redacted before the cut: parts, reply, wake sources and agent.toml updates. The JSON response keeps a second pass. Test: test_a_secret_across_a_cut_never_shows_its_start. It puts a secret across the cut of a tool result, of the final text and of a wake case.
- S2: The parts of an ended turn stay in a PartCache (64 turns, 8,000,000 characters). The key is the agent, the run, the mark of the newest snapshot file (sequence, change time, size) and the secret forms. Empty ended turns are cached too. The snapshot parse and the part build run in a worker thread (asyncio.run of the store calls in asyncio.to_thread). The JSON encoding runs in a worker thread. The UI polls only GET .../turns/{turn_id} while a turn runs. The page refetches on code_wakes events and when the polled turn ends. Tests: test_a_poll_parses_only_the_running_turn, test_the_cache_keeps_its_limits, and the vitest cases in 'polls and caches of a running turn'.
- S3: The key of a full part holds the end time of an ended turn. For a running turn it holds the kind, the call ID, the status and the text sizes of the part. staleTime is 0 for a running turn. samePart drops a loaded part with another kind, call ID or text size.
- N1: The reader reads no history folder or brain folder that is a symlink (lstat). Test: test_a_symlinked_history_folder_is_never_read. It does not check the root owner, as brain does.
- N3: reply_size and reply_cut are new turn fields. The UI shows a note when the reply is cut. The text of a chat source is capped at 16,000 characters. validation_errors stays uncapped.
- N4: The redaction replaces the raw value and both JSON escape forms.
- Not applied: N2 (no size cap of a snapshot file; it needs a new history state), N5 to N10 (no change asked, low impact), N11 (the lead resolves the CHANGELOG conflict at the merge). impl2 is not merged yet: the lead merges TASK-71 first.

Merge of impl2 with TASK-71 (commit fc985c5).

- Conflict: hagent/CHANGELOG.md Unreleased. Kept the TASK-72 entries and the TASK-71 entries. The 0.5.6 section of impl2 follows.
- Auto-merge defect: frontend/src/events.ts got a second code_wakes branch after the tools branch. eslint no-dupe-else-if found it, and the branch could never run. One code_wakes branch now refetches the transcript page. For turn_started and turn_ended, it also refetches the inspect queries.
- Turn cost: each transcript turn has the new field cost (cost_usd, model_calls, input_tokens, output_tokens). It is the sum of the provider_calls rows of the meter ID of the turn (code-<agent ID>-<turn ID>). The value is null when the turn made no provider call. The value is not cached, so a running turn shows the calls so far. The turn line shows the cost and the model calls, with the tokens in the tooltip, and a Trace link to the invocation of the turn. Tests: test_each_turn_shows_its_cost and an assertion in the first vitest. docs/api.md documents run_id as the invocation ID, and documents cost.
- Checks: pytest test_code_transcript, test_code_turn_cost, test_code_conversation, test_code_chat, test_migration_1480, test_inspect and test_app (252 passed). ruff, ruff format --check and mypy strict (409 files) pass. npm run check passes (430 tests).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The code agent chat shows only conversation turns with labelled wake sources, and each turn shows thinking, tool calls, background tasks, compaction and the reply, collapsible and live. Verified by review-72, backend and vitest tests, and mise run check on impl2. Released in 0.5.7.
<!-- SECTION:FINAL_SUMMARY:END -->
