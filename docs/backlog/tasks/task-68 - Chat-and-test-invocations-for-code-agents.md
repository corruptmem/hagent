---
id: TASK-68
title: Chat and test invocations for code agents
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 11:04'
updated_date: '2026-11-29 19:24'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 100000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On the live system (0.5.0) a chat message to a code agent ends with code_source_unsupported ('code agents do not run chat invocations in this version'), and POST api/agents/{id}/test does the same. So the operator cannot talk to the conversation of a code agent or test its code from the UI. Waker.chat exists (TASK-66.8.1) but no route feeds it. Route chat messages of a code agent to a chat wake reason (a turn of the conversation), and route test invocations to the one-off test worker of TASK-66.8.4 (dry run).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A chat message to a code agent starts a conversation turn with the chat wake reason, under the turn limits, and its reply shows in the chat timeline
- [x] #2 A test invocation of a code agent runs its code on a one-off test worker as a dry run and returns the result and the would-be writes
- [x] #3 With code_agents off, both behave as today, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Router: _code_refusal allows source chat and test (dry_run) for code agents when code_agents is on; other sources keep code_source_unsupported. With the flag off, code_runtime_missing as today.
2. Waker: chat tickets. A chat message {invocation_id, text, at} merges into the wake; a future per invocation ID resolves when a turn with the message ends ok (reply text) or when the app drops it (requeue limit). A failed or interrupted turn requeues it and the ticket goes back to pending. In-memory state pending/running with a reason for the timeline and the POST response.
3. TurnOutcome gets reply; ConversationRunner returns the final model text. wake_text: chat is the operator's message in the chat (plain text, not a data frame); preamble rule: answer in the final text.
4. Router _run_code: chat -> CodeComponent.chat (waits for the ticket) -> result = reply text, path code. Timeline shows queued/running/pending and the reply. Chat POST returns the turn state for code agents.
5. Test: router dry-run job -> CodeComponent.test -> OneOffRunner with CodeCalls dry_run (no HA write), capture of planned and denied calls; TestOutcome carries the code run; test_json adds planned_calls, denied_calls and a code block (status, stdout, stderr, exception, traceback, wall time).
6. Frontend: TestPanel shows status, error and logs of a code run; chat shows a pending status.
7. Tests: chat turn and reply in the timeline, pending when a turn runs, flag off behaves as before, test invocation never writes to HA, chat turn keeps scope and shadow checks.
8. Docs: api.md, design-code-first.md, CHANGELOG Unreleased.

9. Review decisions: a dry run branches before CodeRuntime.invoke (never the warm worker); the one-off runner is built in start() without models; a chat without a conversation runner is refused at once; a spent daily budget keeps the wake pending (pre-check in maybe_start) so a chat message is not dropped; planned calls keep the raw request dicts; chat is idempotent by invocation ID and _recover queues a running code-chat row again; the preamble no longer says the conversation never answers; the timeline adds the pending reason from the waker; sample states: pass them if ToolContext can carry them, else state that code tests ignore them.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented:
- Router: _code_refusal lets chat and test of code agents through when code_agents is on (review, system, fork, parent stay code_source_unsupported). _run_code branches before CodeRuntime.invoke: a dry run goes to _test_code, a chat message to _chat_code. _recover queues a running code-chat row again instead of an app_restart fallback.
- Waker: send_chat/chat_state/forget_chat chat tickets keyed by invocation ID. The merge is idempotent by ID. A ticket ends on an ok turn (reply = final text) or when _requeue drops the message; a failed or interrupted turn reopens it. A refusal comes at once with code_runtime_missing or code_chat_unavailable (no runner). WakeParts.budget_left: no turn starts while the daily budget is spent (app wires remaining_usd of the meter).
- Conversation: TurnOutcome.reply (compare=False) = the final model text, cut at 64 KiB. The prompt shows chat as the operator's message in the chat (not in a data frame). The preamble no longer says the conversation never answers; a new rule says to answer in the final text.
- Lead note (TASK-66.18): the transcript stays in the step store. The one seam is TurnOutcome.reply -> the result of the chat invocation, the same ops record every invocation has. There is no second copy of the history.
- Test: code/test_invocation.py run_test on the OneOffRunner (now built in start() without models), CodeCalls dry_run, for_code().with_shadow(MemoryShadow()), with_states for sample states. PlannedCapture keeps the raw request dicts. test_json adds a code block (status, output, traceback, calls).
- Chat API: the timeline marks waiting code chat messages as pending with code_turn; the POST response has turn for code agents (waits at most 2 s).
- Frontend: ChatStatus pending (polled as open), reason shown in place of the reply; TestPanel shows the status, the error and the code run (stdout, stderr, exception, traceback, calls).
- Tests: app/tests/test_code_chat.py (14 tests); the flag-off test in test_code_runtime.py now also covers chat and test.
- Docs: api.md (Code agent invocations, Wake reasons, Test invocation of a code agent, Chat), design-code-first 11.5, CHANGELOG Unreleased.
- Known limit: when several chat messages merge into one turn, each gets the same reply.

Review fixes (commit b0ca379):
- The router resumes a code chat after a graceful app stop, as after a crash (_recover).
- A turn that the budget stops is held: its error has the prefix 'budget: ', failed_streak skips it, and the waker waits BUDGET_WAIT (10 minutes) before the next turn. The chat message stays pending.
- send_chat is idempotent by invocation ID.
- A chat with code_agents off returns 202 again (the timeline shows failed, code_runtime_missing).
- A test covers the pending state in the POST response.

Check results:
- lint, mypy, integration checks and frontend (398 tests) pass.
- The full pytest run on the shared host had 49 failed and 722 errors. The cause: the per-user quota on /dev/shm (Errno 122, sqlite disk I/O errors) and host load. After I cleared the scratch folder, a rerun of the 17 affected files passed (669 passed, then the last 202 failures passed).
- Markdown timing tests fail under load and pass alone.
- test_the_step_budget_bounds_the_handler_result_check is a timing test. It fails on the unchanged base too.

Known limit: when several chat messages merge into one turn, each message gets the same reply.

Review fixes, round 2 (commits 83eb6f8, cba6354):
- B1: wake_text puts each chat message in its own registered tag hagent_chat through framing wrap. The text stays operator text. Framing tags in it are escaped, and a heading in it cannot start a new wake reason. The preamble says this.
- S1: migration 1470_code_turn_reply.sql adds code_turns.reply. _end stores the final text of each ok turn. send_chat finds an ended ok turn that holds the invocation ID (wake_store.answered_chat) and ends the ticket at once with that reply. No second turn runs after a stop or a crash after the turn.
- N0: a router cancel with a reason other than app_stopped calls CodeRunner.drop_chat. The waker removes the message from the pending wake. A running turn that holds it does not put it back (_kept, under the turn lock).
- N1: Waker.check_chats ends a waiting chat ticket with agent_off (agent off or deleted) or code_runtime_missing (code_agents off). The message leaves the pending wake. tick and the agents and settings change events run it. ChatReply has a code, and the router uses it as error_code.
- N5: CodeComponent.test runs at most MAX_PARALLEL_TESTS (2) test invocations per agent. A third ends with the error code test_busy.
- N7: frontend/src/screens/chat/CodeChat.test.tsx renders a pending entry with code_turn.reason.
- N8: design-code-first 11.5, api.md (chat, wake reasons, test invocation) and the CHANGELOG describe the new rules.
- Tests: 9 new tests in app/tests/test_code_chat.py.

Check results:
- test_code_chat, test_code_conversation, test_code_runtime, test_code_shadow, test_code_wakes, test_code_component: 425 passed, 2 skipped (root and template env). After the lock fix, test_code_chat and test_code_wakes: 65 passed.
- test_router*, test_chat*, test_migrations, test_migration_1450: 124 passed.
- ruff check, ruff format --check, mypy strict: pass. npm run check: pass (401 vitest tests).
- I did not run the full pytest suite or the integration checks in this round.

Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round. Re-review accepted the fixes (chat text framed in hagent_chat, run at most once, drop on cancel, end on agent off, 2 parallel tests per agent). Open note R1: unicode look-alike tags are not folded (same limit as all frames).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Chat messages to a code agent wake a conversation turn under the turn limits, framed as operator text, run at most once, with the reply in the chat timeline; test invocations run on a one-off worker as a dry run and return the result, the planned calls and the logs. Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round.
<!-- SECTION:FINAL_SUMMARY:END -->
