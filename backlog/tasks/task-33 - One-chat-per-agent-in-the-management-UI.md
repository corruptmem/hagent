---
id: TASK-33
title: One chat per agent in the management UI
status: To Do
assignee: []
created_date: '2026-11-22 02:51'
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
- [ ] #1 The management API has no chat conversation routes. One route lists the chat timeline of an agent (all history entries with their source, paged), and one route sends a chat message
- [ ] #2 Chat messages of one agent run one at a time in one chat queue, outside the concurrency mode of the agent, and do not wait for invocations from other sources
- [ ] #3 router.chat_max_lanes and the chat_conversations table are removed; a new migration drops the table, and the upgrade from a database with 0403 applied passes
- [ ] #4 The chat screen shows one timeline per agent: chat turns in full, other sources as collapsed entries with source, time, status and a trace link; it has no new-conversation control
- [ ] #5 In-chat approvals, manual review and manual compaction work as before from the single chat
- [ ] #6 Assist conversations keep their conversation IDs and their own queues; compaction carries the latest chat messages as one conversation
- [ ] #7 docs/design.md and docs/api.md describe the single chat, and mise run check passes
<!-- AC:END -->
