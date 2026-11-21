---
id: TASK-23
title: 'Chat screen in the management UI, with manual review and compaction'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 20:51'
updated_date: '2026-11-21 23:34'
labels:
  - app
  - frontend
dependencies:
  - TASK-24
references:
  - app/src/hagent_app/router/component.py
  - app/src/hagent_app/turns/summaries.py
  - app/src/hagent_app/scheduler/component.py
  - frontend/src/screens
documentation:
  - docs/design.md
  - docs/api.md
priority: medium
type: feature
ordinal: 23000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI has no way to talk to an agent. A person can chat only through Assist in HA, or send one dry-run turn with the test invocation (`POST api/agents/{id}/test`). A person also cannot start a review (design section 14) or a compaction (design section 13.1) on demand. They must wait for the schedule or for a size limit.

This task adds a chat screen for each agent in the management UI. Chat turns are real turns: the same tools, scopes, approvals, budget, history and knowledge stores as an Assist conversation. The screen also has two actions: start a review now, and compact the current conversation now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The management API can start a chat conversation with an agent, send a message, and list the messages of a conversation; docs/api.md describes these endpoints
- [x] #2 A chat message runs a real agent turn through the router, in the conversation lane, with the scope check, approvals and budget of the agent; rules do not answer chat messages, as for Assist
- [x] #3 The chat screen shows the conversation, the agent replies, the tool calls of each turn, the cost of each turn, and a link to the invocation trace
- [x] #4 The chat screen shows a turn that waits for approval, a turn that fails, and a turn that the budget blocks, each with a clear status
- [x] #5 A "Run review now" action sends an invocation with the source `review` to the agent queue; the screen shows its status and links to its trace
- [x] #6 The chat, review and compaction actions are refused for an agent that is turned off, with a clear error
- [x] #7 The API accepts these requests only through the Ingress guard, as for the other management endpoints
- [x] #8 Tests cover the endpoints, the router path, the review and compaction actions, the refusal cases and the UI screen; tests do not need a live HA or a provider API
- [x] #9 Design section 9 (invocations) or section 15 and docs/api.md describe chat from the management UI
- [x] #10 A person can start a new conversation and reopen a recent conversation; the conversation uses the single agent history (TASK-24), with the latest messages of the conversation kept in full
- [x] #11 A "Compact now" action starts a new history epoch for the agent at once (TASK-24): the summary model compacts the current epoch, and the trace shows the summary that replaced the original text
- [x] #12 An approval request from a turn that starts in the chat screen, for any agent and any tool, appears in the chat as an approval card with Accept and Reject; the runtime does not send it to a phone or to the approver chain
- [x] #13 Only a person who may approve for that agent can accept in the chat; a chat approval follows the same expiry, re-check after accept and audit rules as other approvals, and the approvals screen lists it
- [x] #14 If the chat is closed, the request stays open until it expires and the chat shows it again when the person reopens the conversation
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Router: add source 'chat' (needs a conversation ID, no rules, conversation lane with key chat:<id>; not in LINK_SOURCES). Retrieval mode 'assist' also serves chat. history.conversation_key matches.
2. ToolContext gets 'source' from TurnInput.source. ApprovalService.request: for source 'chat', insert the row with channel 'chat', skip notifier send/clear, keep insert, wait, expiry, stale re-check and audit. Notification answers to a chat request count as not_approver. Migration 0403 adds approval_requests.channel; records and API show it.
3. Approver identity: the chat card uses the existing POST api/approvals/{id}/answer (X-Remote-User-Id from a Supervisor peer only; global approver list; never from the body).
4. New chat component (app/src/hagent_app/chat): routes under api/agents/{id}/chat: list and create conversations, read messages (with tool calls, cost, status, pending approvals), send a message (202 + invocation ID), run review now (follow-up semantics), compact now (TurnsComponent.start_epoch; metered against the agent budget; budget stop gives a clear error). Off agents get 409 agent_off. Conversations are derived from invocations with source chat; the server makes the ID.
5. Compaction trace: the first turn of a new manual epoch records an 'epoch' compaction with the summary; the chat card links to that turn once it exists.
6. Frontend: Chat tab in the agent view (conversation list, messages, tool calls, cost, trace links, status chips for waiting/failed/budget, approval cards, review and compaction actions). Events invalidate; poll while a turn runs.
7. Tests (pytest + vitest), docs/api.md, design 9.1/15, frontend README. Screenshots at 390/1280 px, light/dark.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (task-23):
- Source: a new invocation source 'chat'. It needs a conversation ID. The router runs it in the lane '<agent>/chat:<conversation>'. Rules do not answer it. Retrieval mode 'assist' also serves it. The link refuses 'chat' (LINK_SOURCES), so only the chat API makes chat turns. Assist settings do not apply to chat, because only Ingress (HA administrators) reaches the management UI.
- ToolContext.source comes only from TurnInput.source. The approval service sends a request of a chat turn to the chat: no notifier send and no clear. Insert, waiter, expiry, re-check after accept (approval_stale) and answer records stay the same code path.
- Channel: the app derives approval channel from invocations.source (a SQL CASE in the approval columns). A stored column was not possible: on a fresh database migration 0403 runs before 0900_approvals, so 0403 cannot alter approval_requests. The derived value lives in one place and never changes.
- Approver identity: the chat card uses the existing POST api/approvals/{id}/answer. The approver comes only from X-Remote-User-Id from the Supervisor peer (or the dev flag). The body never names the approver. 'May approve for that agent' means the global approver list (record.approvers and current approvers): definitions have no per-agent approvers. Chat answers record answered_via 'api', because the CHECK constraints allow only 'notification' and 'api'. A notification action for a chat request records outcome 'not_approver'.
- Chat API (app/src/hagent_app/chat): conversations list/create/read, send (202), review (follow-up semantics; one queued manual review), compact (TurnsComponent.start_epoch), epoch read. Conversations are derived from invocations with source chat; the server makes the ID. A conversation ID of another agent or source gets 409 conversation_not_chat. Responses redact API keys and the link secret.
- Trace gap (agreed with t3): a manual epoch starts outside any turn, so no trace shows it until the first turn of the new epoch. That turn records an 'epoch' compaction with the summary (migration 0403 adds history_epochs.trace_turn_id; one conditional UPDATE picks the turn). The chat card links to that trace once it exists (GET .../chat/epochs/{n}).
- Metering: the summary call uses the model factory with the agent ID, so ProvidersComponent meters it against the agent budget. task-30 sets purpose 'summary'. The row has no invocation ID; the cost query uses a LEFT JOIN, so the cost screen counts it under path 'other'. A budget stop gives 409 budget_exceeded. Evidence: test_compact_now_starts_an_epoch_and_traces_the_summary (agent ID + purpose), test_compact_now_refused_by_the_budget.
- Frontend: Chat tab in the agent view (src/screens/Chat.tsx). Query keys under 'inspect', so invocations events update it; approvals events too; polls every 2 s while a message is open.
- Screenshots: 390 px and 1280 px, light and dark, in the lead scratchpad task23-shots (mock API, headless Chrome).
- Validation: mise run check passes after merge of impl2 (1246 app tests, 166 frontend tests, integration tests).
Proposals for follow-up (not created): (1) a live install check of a chat approval through real Ingress; (2) a per-conversation delete or archive action; (3) streaming of turn progress through the events WebSocket instead of a 2 s poll.

Security review 2, L1 fixed:
- (a) Migration 0403_chat (not yet on impl2) now also creates chat_conversations (id, agent_id, created_at). POST .../chat/conversations records the ID. Send refuses an ID that create did not make for this agent: 404 conversation_not_found. The unused conversation_exists helper is gone.
- (b) RouterConfig.chat_max_lanes (default 3, at least 1, ConfigError otherwise) caps the chat lanes of one agent that have queued or running messages. The router checks it under its lock. One more busy lane gets queue_full (HTTP 429). A message to a busy lane only queues.
- Tests: test_send_refuses_a_conversation_id_that_create_did_not_make, test_busy_chat_conversations_of_an_agent_are_capped, test_chat_lane_limit_option_is_checked. Docs: docs/api.md Chat, design 9.1, app/README router steps.
- mise run check passes (1249 app tests, 166 frontend tests, integration).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added chat from the management UI. Chat messages are real turns (source chat) through the router in a conversation lane, with the scope check, approvals, budget and the one agent history; rules do not answer them. Approval requests of chat turns wait in the chat (no notifier), and only an approver named by the Ingress user header can answer them through the existing approvals answer route. The chat screen (agent view tab) shows replies, tool calls, cost, statuses (waiting for approval, failed, blocked by budget), trace links, approval cards, 'Run review now' and 'Compact now'. A manual compaction starts a new epoch at once; the first turn of the epoch shows the summary in its trace. Off agents get 409 agent_off. Evidence: app/tests/test_chat.py (21 tests), app/tests/test_chat_approvals.py (15 tests), frontend/src/screens/Chat.test.tsx (13 tests), test_api_doc, headless screenshots at 390/1280 px light/dark; mise run check passes. Docs: docs/api.md 'Chat', design sections 7.2, 8, 9.1, 9.6, 13.1, frontend README.
<!-- SECTION:FINAL_SUMMARY:END -->
