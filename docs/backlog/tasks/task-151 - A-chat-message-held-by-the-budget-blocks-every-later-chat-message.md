---
id: TASK-151
title: A chat message held by the budget blocks every later chat message
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 14:37'
updated_date: '2026-12-04 15:10'
labels:
  - app
  - bug
dependencies: []
priority: high
ordinal: 194000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-04: a code agent's chat invocation from before the 0.5.38 upgrade had no operator flag; with the agent budget spent it waited (by design, TASK-142), but it stayed 'running' at the router and every later chat invocation queued behind it, including flagged operator messages. The conversation was wedged until the budget changed. A held message must not block later messages: flagged messages must start an operator turn, and the held one must keep its place without holding the queue.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With the agent budget spent, a later flagged chat message starts an operator turn even when an earlier unflagged message waits
- [x] #2 The held message runs when the budget allows, in its original order relative to other unflagged messages
- [x] #3 The UI shows the held message as waiting for budget, not as running
- [x] #4 A test reproduces the live case
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Router: a code chat message that the budget holds frees its conversation lane (_Job.released, excluded from _Lane.active), so the next message reaches the waker. The job stays in running for stop and cancel.
2. CodeRunner.chat / CodeComponent.chat / Waker.send_chat take an on_held callback. _ChatWait.set_reason calls it once when the reason becomes BUDGET_HELD.
3. Waker: unflagged pending messages get BUDGET_HELD when an operator turn starts or finds no flagged message; _held returns BUDGET_HELD for an unflagged message during an operator turn; a turn that the budget stops reopens its messages as held.
4. Keep one chat message at a time while the budget is free (one turn per message, no shared reply).
5. Tests in app/tests/test_chat_held.py (live case), design 9.6 text, changes/TASK-151.md.

6. Held messages still count toward the chat queue size (_Lane.held in _mode_refusal), so the bounded pending wake (MAX_ITEMS 50) never drops a message without notice. A turn that the budget stops marks the other pending chat messages held.

7. Review S1: on_held runs on each change to BUDGET_HELD, and a new on_taken runs when a turn takes the held message. The router sets job.released True/False from the two signals, so a taken held message holds the chat queue again. A flagged message counts only held flagged messages toward the queue bound.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause: the router chat lane (conversation 'chat', mode queued) kept the first message active for the whole await of code.chat. After the restart, _recover resumed the unflagged running row; the waker held it for the budget, so every later chat stayed queued in lane.waiting and never reached send_chat. The waker never saw the flagged messages.
Fix: release the lane only when the waker holds the message for the budget (on_held), at send time or later (operator turn starts, no flagged message, budget-stopped turn). Releasing on every hand-off was rejected: two messages in one turn get the same reply text in the timeline.
Behaviour change: held messages that run when the budget is free run in one turn and get the same reply.
Tests: test_chat_held.py (4 tests). The live-case test times out with on_held=None in the router. Touched suites (test_chat_held, test_code_chat, test_operator_turns, test_code_wakes, test_router, test_chat, test_changelog) pass; ruff and mypy pass. Full check not run (lead runs it after merge).

Review follow-up: a released job was neither waiting nor active, so held messages had no bound; Wake.add_chat keeps the last 50 and would drop the oldest without notice. _mode_refusal now counts held jobs (waiting + held >= assist_queue_size, default 10). A turn stopped by the budget now calls _mark_held for the other pending messages. I did not spawn _after on a held turn: if budget_left reports free while the meter refuses, it could loop. Tests: 6 in test_chat_held.py, stable over 8 runs; touched suites pass.

Review S1 fix: _ChatWait.held tracks the hold. set_reason(BUDGET_HELD) calls on_held on each change into the hold; take() (maybe_start, deliver, send_chat) calls on_taken when the message was held. Router: _release sets released True and pumps; _take_lane sets released False. Both are idempotent. Queue bound: _Lane.held(operator=True) counts only held flagged messages, so held unflagged messages never refuse a flagged one; each kind has its own bound (default 10 + 10, below the pending-wake limit of 50). The sleep-based negative check now asserts that the second message waits in the router lane. New tests: router-level S1 probe (also calls deliver), budget stop after a hold then a flagged message, signal order held/taken/held, queue bound for flagged messages. Mutation checks: each new test fails with its fix reverted. Touched suites: 210 passed; ruff and mypy pass.

Lead: review S1 fixed (13e9439e); re-review R1 accepted and documented (a message arriving before the held turn starts can join it, as any message joins a starting turn).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A budget-held chat message frees the router's chat queue (on_held) and takes it back when its turn starts (on_taken); flagged messages start operator turns meanwhile; held messages keep their order; per-kind queue bounds. Verified by test_chat_held (router-level probe, budget stop after hold, signal order, queue bound), a review and a re-review.
<!-- SECTION:FINAL_SUMMARY:END -->
