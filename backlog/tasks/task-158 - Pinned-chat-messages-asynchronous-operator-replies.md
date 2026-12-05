---
id: TASK-158
title: 'Pinned chat messages: asynchronous operator replies'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-05 01:09'
updated_date: '2026-12-05 01:13'
labels: []
dependencies: []
ordinal: 201000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Replace operator questions with pins. A code agent pins a chat message that needs a response from the operator. The operator replies to that message directly and unpins it. Nothing waits.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Agents pin and unpin their own chat messages (or post and pin in one call) through a self tool and the client library, with a short title
- [ ] #2 The chat shows pinned messages in a pinned bar; the operator replies to a pinned message in place, and can reply and unpin in one action; the agent wakes with the reply and the message it answers
- [ ] #3 API routes list pins per agent and across all agents, reply to a pin and unpin; an HA notification without model text tells the operator about a new pin; a per-agent HA sensor counts open pins
- [ ] #4 Open operator questions migrate to pins; operator.ask is removed with a clear error that points to the pin tool; docs and skill texts updated
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Tables code_chat_posts, code_pins, code_pin_replies + store module (app/src/hagent_app/pins).
2. Tools self.pin / self.unpin / self.list_pins (self group, code agents, client library), scope tests.
3. API routes: per-agent pins, all open pins, reply (through chat send with reply_to), unpin. Prompt renders reply_to with quoted text in a data frame; open pins section in the turn prompt.
4. Migration of pending operator questions to posts+pins (mark delivered); operator.ask tombstone naming self.pin; prompt/skill/goal texts.
5. Pin notifier interface over the approval notifier; pin_notify setting.
6. Link revision: pins field, integration sensor.
7. Frontend: pinned bar, reply actions, overview badge and list.
8. Docs, changelog fragment.
<!-- SECTION:PLAN:END -->
