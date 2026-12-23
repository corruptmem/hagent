---
id: TASK-127
title: A request decision in a chat turn does not end a goal escalation
status: Done
assignee:
  - '@claude'
created_date: '2026-12-02 10:24'
updated_date: '2026-12-02 10:54'
labels:
  - code
  - goal
dependencies: []
type: bug
ordinal: 170000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live evidence 2026-12-02: the operator rejected an operator request of an agent with an escalated goal and sent a chat message at once. One turn ran with reasons request_decision and chat. The goal stayed escalated (no 'resumed' event), and the turn prompt still said escalated, so the agent filed new requests asking to clear it. A later rejection with no chat message resumed the goal at once. Suspect: the answer-turn path (ANSWER_REASONS, TASK-118) or the wake merge drops or ignores request_decisions, so GoalState.start gets decided=False. The goal must resume on any turn that carries an operator request decision.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A turn whose reasons include request_decision and chat resumes an escalated goal and records the resumed event before the prompt is built
- [x] #2 Regression test: a decision and a chat message coalesced into one wake end the escalation
- [x] #3 The turn prompt of that turn shows the goal as active
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce: a decision of the operator that joins a running chat turn (TASK-80.3 deliver) leaves the goal escalated; the same reasons in one start wake resume it.
2. Move the resume branch of GoalState.start into GoalState.resume (idempotent, saves, sets distil).
3. One predicate operator_decided(wake) for _turn and WakeInbox.
4. WakeInbox gets the GoalState of the turn: a joined operator decision resumes the goal, and the inbox text adds the goal status.
5. Tests: one wake (decision + chat), decision joins a chat turn (one resumed event, Status: active in the next request), a packages decision that joins leaves the goal escalated.
6. changes/TASK-127.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause: ChangeRequestService.decide commits the decision to git before it calls Waker.request_decision, and request_decision does not start a turn. A chat message sent at once starts a turn first (Waker.chat kicks it). The decision then joins the running turn through Waker.deliver and WakeInbox (TASK-80.3). GoalState.start ran with the start wake only (decided=False), so the goal stayed escalated. extend_turn records the merged reasons, so the turn shows request_decision and chat.
Fix: GoalState.resume holds the resume branch of GoalState.start (idempotent, saves the goal file, sets distil). WakeInbox gets the GoalState of the turn: a joined operator decision calls resume, and the inbox text adds goal.prompt_text(). One predicate operator_decided(wake) serves _turn and WakeInbox. The answer flag of TASK-118 stays as computed at the turn start. The instructions of a running turn stay fixed; a resume to stale (distil_pending) sets distil, and the goal part of the inbox text tells the agent to distil.
Tests: a decision and a chat in one start wake (passed before the fix, kept as regression guard); a decision that joins a chat turn (failed before the fix; now one resumed event and Status: active after the inbox head); a package decision that joins a turn keeps the escalation. test_code_conversation.py and test_code_goal.py: 151 passed.
Not fixed (out of scope, for the lead): a decision does not end the escalation of an unreadable goal file (GoalState.carry), also at the turn start.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A request decision that joins a running turn now ends a goal escalation through GoalState.resume(); one operator_decided(wake) rule at turn start and mid-turn; package decisions do not resume. Cause: the decision reaches the wake service after the git commit and does not start a turn, so a chat message sent at once started the turn first. Released in 0.5.25.
<!-- SECTION:FINAL_SUMMARY:END -->
