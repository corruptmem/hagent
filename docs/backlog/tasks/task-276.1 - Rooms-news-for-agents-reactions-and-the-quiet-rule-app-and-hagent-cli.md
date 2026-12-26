---
id: TASK-276.1
title: 'Rooms: news for agents, reactions and the quiet rule (app and hagent-cli)'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-26 18:03'
updated_date: '2026-12-26 19:13'
labels:
  - peers
  - machine
  - cli
dependencies: []
parent_task_id: TASK-276
priority: high
ordinal: 447000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app gives each member that can hear one inbox item for the new messages of a room, stores reactions, and stops a runaway talk of agents.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent that can hear gets one item for several new messages, and a mention still arrives at once
- [x] #2 A crash loses no news and gives none two times
- [x] #3 An agent gets no news of a message that it cannot read, of a paused room or with mentions only
- [x] #4 After 30 agent messages in an hour with no person, agent messages wake nobody until a person posts
- [x] #5 Agents and people add and remove reactions, and a reaction wakes nobody
- [x] #6 An agent program that does not say that it can hear gets only mentions
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Commit the API docs and the web types first
2. Migration: member hearing, cursor, quiet latch, reactions
3. rooms/hearing.py (who hears), rooms/news.py (hand-over in one transaction), rooms/reactions.py
4. Service loop, inbox check at the first read, reset before a machine start, activity
5. Channel and management routes, hagent-cli commands
6. Tests, with one removed rule at a time
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on the branch room-chat-app. Touched tests: 684 passed, 60 skipped (they need Incus). mypy, ruff and the checks of hagent-cli pass. 40 rules removed one at a time: a test failed for each. Not done: the full check, a run on a real machine, the merge. A mention that the app refused is news, because the agent gets no room item for it.

Fixed the review findings 1 to 8 and 10. The news keeps its wish for a machine start in room_wakes until the machine runs. Touched tests: 754 passed, 60 skipped (they need Incus). Each fix has a test that fails without it.

Fixed finding A of the second review: a failed start that the news did not ask for is stored as unconfirmed, and the next due message then starts the machine. Also its three low findings. Touched tests: 794 passed, 60 skipped (they need Incus).

Independent review: 10 findings, then 4 more ways to one fault (a failed machine start left an agent deaf). All fixed except two accepted rare cases: a mention refused with inbox_full, and a sender that goes off before the hand-over. The reviewer found no new fault in ab37b819. The older app ran on the new schema. Full mise run check at 329445d7: pass. The real agent program ran against the real app at 6a271b30, also with restarts in a turn.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app gives an agent the new messages of its rooms (room_news), with reactions, a stored quiet state after 30 agent messages, a setting for each member, and a retry of a failed machine start. hagent-cli has room react, unreact and hearing. Verified with the full check, an independent review with probes, and real agent processes on the real app. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
