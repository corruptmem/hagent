---
id: TASK-158
title: 'Pinned chat messages: asynchronous operator replies'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-05 01:09'
updated_date: '2026-12-05 02:52'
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
- [x] #1 Agents pin and unpin their own chat messages (or post and pin in one call) through a self tool and the client library, with a short title
- [x] #2 The chat shows pinned messages in a pinned bar; the operator replies to a pinned message in place, and can reply and unpin in one action; the agent wakes with the reply and the message it answers
- [x] #3 Open operator questions migrate to pins; operator.ask is removed with a clear error that points to the pin tool; docs and skill texts updated
- [x] #4 API routes list pins per agent and across all agents, reply to a pin and unpin; an HA notification (agent name and the redacted pin title, rate-limited) tells the operator about a new pin; a per-agent HA sensor counts open pins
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch pins (7 commits from impl2 2b492bcb). Verification: app tests touched by the branch plus chat, approvals, settings, wakes, transcript and app wiring suites: 1364 + 289 passed (pytest-slot b158). Integration: 114 passed (HA 2026.10.4), 21 passed tests_ha2611, mypy clean. Frontend: npm run check, 574 vitest passed. pre-commit over impl2..HEAD: all hooks pass. Lead still runs the full check after merge.

AC #3 is not checked: the brief asks for the agent name and the pin title in the notice; the AC says 'without model text'. The build follows the brief: the title (model text, one line, 120 characters) is in the notice. docs/api.md 'Pin notice settings' and design-code-first 11.7 record the exception. Routes, user header and the 'Open pins' sensor are done and tested. Lead decides: accept the exception, or drop the title from the notice.

Decisions: message IDs post-<hex> / turn-<id>; a reply goes through ChatComponent.send with reply_to, rendered in a <hagent_data kind="pin"> frame; link revision 11 field 'pins'; operator.ask kept as a registry tombstone (tool_removed); migrated questions marked delivered, so no request_decision burst; pin_notify copied once from phone approvers. The goal stall question still uses the approval service (TASK-159).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Pinned chat messages: self.pin/unpin/list_pins, pinned bar with message text, replies with reply_to, posts without a turn in the transcript, overview list and badges, rate-limited redacted pin notices, Open pins sensor (link revision 11), operator.ask migrated and retired (goal-stall questions stay for TASK-159). Independent review: B1, S1, S2 and nits fixed; full mise run check passed.
<!-- SECTION:FINAL_SUMMARY:END -->
