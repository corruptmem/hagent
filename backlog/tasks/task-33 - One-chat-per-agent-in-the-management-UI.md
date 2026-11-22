---
id: TASK-33
title: One chat per agent in the management UI
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 02:51'
updated_date: '2026-11-22 03:24'
labels:
  - feature
dependencies:
  - TASK-23
  - TASK-24
priority: medium
ordinal: 36000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each agent has one history that all sources share (design section 13.1). The chat screen from TASK-23 still splits the chat into many conversations, each with its own queue, and router.chat_max_lanes (default 3) caps the busy conversations. This split does not match the single history. A new conversation looks like a fresh start, but the agent sees all earlier turns. Two chat turns can also run at the same time on the same history, and they do not see each other.

Replace the conversations with one chat for each agent. The chat screen shows the history of the agent: chat messages and replies in full, and turns from other sources (automations, schedules, events, reviews, AI Tasks, Assist) as collapsed entries. Chat messages use one queue for each agent, so they run one at a time and do not wait for background work. Assist keeps its conversation ID, because HA sends and expects it. In the history, the chat counts as one conversation, so compaction still carries its latest messages.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The management API has no chat conversation routes. One route lists the chat timeline of an agent (all history entries with their source, paged), and one route sends a chat message
- [x] #2 Chat messages of one agent run one at a time in one chat queue, outside the concurrency mode of the agent, and do not wait for invocations from other sources
- [x] #3 router.chat_max_lanes and the chat_conversations table are removed; a new migration drops the table, and the upgrade from a database with 0403 applied passes
- [x] #4 The chat screen shows one timeline per agent: chat turns in full, other sources as collapsed entries with source, time, status and a trace link; it has no new-conversation control
- [x] #5 In-chat approvals, manual review and manual compaction work as before from the single chat
- [x] #6 Assist conversations keep their conversation IDs and their own queues; compaction carries the latest chat messages as one conversation
- [x] #7 docs/design.md and docs/api.md describe the single chat, and mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: chat messages use one fixed conversation ID `chat` (constant CHAT_CONVERSATION). The queue key is <agent>/chat:chat, mode queued, size assist_queue_size. Remove router.chat_max_lanes and the lane cap. Ignore an old router.chat_max_lanes option key with a warning.
2. Epoch carry: group carried messages by (source, conversation ID), so that the chat is one conversation and an Assist ID never merges with it.
3. Migration 0404_chat_single.sql drops chat_conversations. Test: apply all migrations before 0404 to a scratch DB with chat rows, then 0404.
4. API: remove the conversation routes. Add GET api/agents/{id}/chat/timeline?before=<cursor>&limit=<n> (newest first, all sources, epoch markers) and POST api/agents/{id}/chat/messages. Keep review, compact and epochs routes. Keep approval security unchanged.
5. Front end: one timeline per agent with infinite paging (Load older), chat turns in full, other sources collapsed (source, time, status, trace link), epoch markers with the summary. No new-conversation control. Keep approval cards, polling, actions, Ask the admin agent prefill.
6. Docs: api.md Chat, design.md 9.1, 9.6, 13.1, help text, README, builtin reference files if they mention it.
7. Tests (pytest, vitest), screenshots at 390 px and 1280 px light/dark, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions:
- Chat messages use the fixed conversation ID `chat`. Queue key `<agent>/chat:chat`, mode queued, size router.assist_queue_size. The chat stays a conversation source, so the router, the prompt and the knowledge index need no special case.
- The epoch carry now groups by (source, conversation ID) through conversation_key. The chat is one conversation. An Assist conversation with the ID `chat` stays apart. Old chat rows with hex IDs count as their own conversations until the next compaction.
- The timeline lists invocations (not history_entries). Reason: invocations include queued and running chat messages and their approval cards, and carried `message` copies never show twice. Non-chat invocations that the router refused at once (path NULL, status error) are left out: they never reached the history.
- Cursor: invocations.rowid of the oldest item of a page. Order: created_at DESC, rowid DESC. A cursor of another agent gives 400 invalid_query.
- Epoch markers come from history_epochs. A turn can start an epoch (epoch 1 starts in the first turn), so the marker has an anchor: MIN(epoch.created_at, oldest invocation whose turn entry is in the epoch). The marker sorts just before the turn at its anchor, and shows on the page whose invocations span the anchor.
- router.chat_max_lanes: no settings code, settings UI, settings default or HA app schema (hagent/config.yaml has no router section) holds it, so the live HA cannot have it stored. The router still drops the key from options.json with a warning (REMOVED_OPTIONS). Other unknown router keys still fail.
- Migration 0404_chat_single.sql drops chat_conversations and its index. No other code used the table.
- Builtin reference parts use headings that did not change (Invocation, Agent definition); the api.md Chat section is not a reference part.
Validation:
- pytest tests/test_chat.py: 26 passed (timeline order, other sources, refused invocations, paging with cursor, chat queue one at a time outside mode single, body conversation_id ignored, removed option, upgrade test applies every migration except 0404 with chat rows, then the real runner applies 0404).
- tests/test_turns.py::test_new_epoch_carries_the_chat_as_one_conversation.
- vitest Chat.test.tsx: 16 passed (one chat, no new-conversation control, collapsed sources, epoch marker with summary and trace, Load older entries with cursor, approvals, review, compaction).
- Screenshots 390/1280 px, light/dark, with a mocked API: scratchpad task33-shots.
- mise run check: passed (1451 app, 53 integration, 195 frontend tests).

Review fix: the row of a collapsed entry now shows the trace link (it was inside the closed details). The message box key includes the agent ID. A send clears the about search value. Screenshots taken again with the entries collapsed. mise run check passed again (1451 app, 53 integration, 196 frontend tests).

Lead review: merged into impl2 (b70de01). mise run check passes on impl2: 1451 app, 53 integration, 196 frontend tests. Screenshots checked.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Replaced the chat conversations with one chat for each agent. Chat messages use the fixed conversation ID chat and one chat queue per agent (mode queued, outside the concurrency mode). Removed router.chat_max_lanes (the router ignores an old key) and the conversation routes. Added GET chat/timeline (all sources, newest first, rowid cursor, epoch markers with an anchor) and POST chat/messages. Migration 0404 drops chat_conversations. The epoch carry groups conversations by source and ID, so the chat is one conversation. The chat screen shows one timeline: chat turns in full, other sources collapsed with source, time, status, cost and trace link, and epoch markers with the summary. Approvals, review and compaction work as before. Deviation from the brief: the timeline pages over invocations, not history_entries, so queued and running messages and their approval cards show, and carried copies do not show twice. Verified with pytest (test_chat.py 26 tests, including the upgrade from a database with every migration but 0404, and a new carry test in test_turns.py), vitest (Chat.test.tsx 17 tests), screenshots at 390 and 1280 px in light and dark, and mise run check.
<!-- SECTION:FINAL_SUMMARY:END -->
