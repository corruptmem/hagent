---
id: TASK-71
title: Show the cost and trace of code agent conversation turns
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 23:52'
updated_date: '2026-11-30 09:13'
labels:
  - code-first
  - bug
dependencies: []
priority: high
ordinal: 110000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator report 2026-11-29: the Invocations trace of a chat message to a code agent shows $0 and 'code execution', but the reply is model text. Cause: the router records chat replies of code agents with path=code (router/component.py, _chat_code), the same path as a code run, and the meter records the turn's model calls under invocation_id code-<agent>-<turn> (code/conversation.py), which no invocation row links to. Turns from other wake reasons (schedule, error, attention) have no invocation row at all, so they show only in the Cost view. Fix: a distinct path for conversation turns (for example 'conversation'); link each chat invocation to the turns that answered it and show their summed cost, tokens and model calls; give each code turn a visible record in the Invocations screen (source = its wake reasons) with its cost and a trace of its model and tool calls; keep the daily budget accounting unchanged.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A chat invocation of a code agent shows the path conversation, the turn IDs that answered it, and their summed cost and tokens; a test proves the sum matches the meter
- [x] #2 Each code turn (any wake reason) appears in the Invocations screen with its cost, tokens, status and a trace of its model and tool calls
- [x] #3 The Cost view totals and the budget checks do not change, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1480: rebuild invocations with the path conversation; table code_turn_tool_calls; rows for old turns from code_turns and the meter; old chat rows of code agents get the path conversation.
2. One invocation row for each code turn, ID code-<agent>-<turn> (the meter ID), source wake:<reasons>, written in the same transactions as code_turns (start, end, interrupt). The router recovery, the link last result, the chat screen and the export skip these rows.
3. Chat invocations of code agents get the path conversation. The list and the trace link each chat invocation to the turns that held it (code_turns.wake) and sum their meter rows; the chat row cost stays 0, so the summary does not count twice.
4. The conversation runner captures the run messages (capture_run_messages) and stores the tool calls of the turn; the trace shows them as a turn entry.
5. UI: path conversation in the filters and summary; links between chat invocations and turns; summed cost.
6. Tests for AC 1-3; docs api.md, design-code-first.md, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the turn rows. Each conversation turn has an invocation row: ID code-<agent>-<turn> (the meter ID), source wake:<reasons joined with +>, path conversation, queue <agent>/wake, source key wake, agent_version from agents.current_version. wake_store.start_turn, end_turn and interrupt_running write the row in the same transaction as code_turns (code/turn_rows.py). Status: ok, error (turn_failed or budget), cancelled (interrupted). cost_pusd is the sum of provider_calls at the end.

Kept the turn rows out of router work. router store.pending skips source 'wake:%'. The link last result, the chat timeline (_SHOWN) and the invocation export skip them too. These readers hold the SQL text as a literal: an import of hagent_app.code from there makes an import cycle. InvocationRequest refuses the wake: source, so code.test_invoke on a turn row gives unsupported_invocation.

Linked chat to turns on read. Chat invocations of code agents have the path conversation (router _chat_code). The list and the trace add answered_by: the code_turns rows whose wake.chat holds the invocation ID, in any status, with the summed cost, model calls and tokens of their provider calls. The chat row keeps cost 0, so the invocation summary counts each provider call once. Turn rows get turn: turn_id, reasons, status, reloaded, chat_invocation_ids.

Stored the tool calls. ConversationRunner._turn wraps the run in pydantic_ai capture_run_messages. _save_tool_calls takes the messages with the run_id of the last message and writes code_turn_tool_calls. Executor results with ok false give their error code; outcome retried and no return give retried and no_result. The trace builds one turns-shaped entry from the row, the wake and the stored calls. A failed call takes the first unused denied audit row of the same tool and error code.

Migration 1480: rebuilt invocations with the path conversation (same rowids and indexes), moved old chat rows of code agents from code to conversation, wrote rows for old turns of existing agents with the cost from provider_calls, and created code_turn_tool_calls.

UI: path conversation in the filters, the summary and the Cost words. List rows of chat messages show the turn cost and tokens. Turn rows show 'turn: <reasons>'. The trace links chat to turns and turns to chat. events.ts loads the inspect queries again on code_wakes turn_started and turn_ended.

Tests: app/tests/test_code_turn_cost.py (AC1 sum equals the meter, AC2 rows of any reason plus a real-runner trace with a denied tool call, AC3 cost totals and meter _totals equal before and after the rows exist, router recovery skip, interrupt), test_migration_1480.py, and vitest cases in Invocations.test.tsx and Trace.test.tsx.

Notes for review:
- The edit in _turn wraps model_agent.run in a with block. This re-indents lines that TASK-70 can also change. Expect a merge conflict there.
- code_turn_tool_calls has no prune. Each result holds at most 20,000 characters, and each turn holds at most 2,000 calls. turns.max_tool_calls (default 400) limits the calls of one turn. So one turn holds at most about 8 MB, and the table grows with each turn.
- chat_turns and _turn_infos use json_each on code_turns for each list page and trace. No index covers them. An index or a stored link fixes this if the table becomes large.
- by_path of the Cost view moves the turn cost from none to conversation. The totals and the budget do not change. The invocation summary total now includes the turn cost, which it did not show before.

Review fix round (82366e0, merge dfbc5c9):
- S1: migration 1480 gives the path conversation only to chat rows with dry_run = 0. A dry run of a chat message keeps the path code. test_migration_1480 has a row with source chat, dry_run 1 and path code.
- S2: _turn_infos reads code_turns by its primary key (the turn number of each ID) and checks the agent in Python. A test checks the mismatch and the query plan.
- S3: new table code_turn_chats (chat_invocation_id, turn_id), primary key on both, index on turn_id. start_turn writes it with the turn row (turn_rows.insert). Migration 1480 fills it from wake.chat. chat_turns and wake_store.answered_chat read it.
- S4: code_turn_tool_calls is now a trace index. Arguments and result previews hold at most 2,000 characters (turn_rows.PREVIEW_CHARS; replaces RESULT_CHARS and ARGUMENT_CHARS of 20,000). New column code_turns.history_commit: the runner stores the brain commit of the turn after _save_brain. The trace turn has history {run_id, path .hagent/history/<run ID>, commit}, and each call has tool_call_id. The Trace screen shows the path and the commit. This replaces the size note above (8 MB per turn): one turn now holds at most about 1.6 MB at the default 400 calls. Retention: note added to TASK-66.16, no prune now. The chat_turns and _turn_infos scan note above is fixed.
- Merged impl2 (TASK-70, 0.5.6). Only hagent/CHANGELOG.md conflicted: Unreleased stays above 0.5.6. code/conversation.py merged cleanly.
- Checks: 335 pytest passed (turn cost, migration 1480, code chat, inspect, code conversation, instruction state, code wakes, router), ruff, ruff format --check, mypy, npm run check (420 vitest passed).

Follow-up commit: the runner stores the trace index before the brain commit again (an app stop during the commit keeps it), and stores code_turns.history_commit in its own write after the commit. The S2 test checks the query plan of the statement that _turn_infos sends (sqlite3 trace callback). docs/api.md: the trace example is marked as a pipeline trace, a history example, and 'the full result' is limited to pipeline traces. Reran: 195 pytest passed (turn cost, migration 1480, code chat, code conversation), ruff, ruff format --check, mypy.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code turns now appear in Invocations with cost, tokens, status and a trace; chat invocations link the answering turns and their summed cost. Verified by the review-71 tests (meter sum, turn rows, unchanged cost totals) and mise run check on impl2 (3786 passed). Released in 0.5.7.
<!-- SECTION:FINAL_SUMMARY:END -->
