---
id: TASK-118
title: 'Goal verifier: explicit turn-end states instead of a fixed rejection count'
status: Done
assignee:
  - '@builder-118'
created_date: '2026-12-02 07:48'
updated_date: '2026-12-02 08:36'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 161000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator 2026-12-02: the fixed GOAL_RETRIES = 3 (accept the answer after 3 verifier rejections) is arbitrary. A model repeats its answer only when it cannot do what the verifier asks in this turn (blocked, waiting, or a demand that does not fit the turn). Replace the count with explicit turn-end states: the verifier accepts the final answer when the turn made milestone progress, or every open milestone is marked waiting (wait_for_milestone), or the agent declared itself blocked with a reason through a new tool (report_blocked, which feeds the escalate() helper of TASK-109/TASK-86), or a done claim was judged (accepted or not). Otherwise it rejects with a concrete instruction naming those ways out. The output retry count becomes a runaway detector only (about 50). Verifier rejections must not count as repeated answers for DetectLoops, and the harness Goal capability's own retry counting must agree with the agent's output retries (TASK-117 found that raising GOAL_RETRIES changed when turns end).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A turn ends ok only in a recorded state (progress, all waiting, blocked, claim judged); each rejection names the ways out
- [x] #2 report_blocked records the reason, shows in the goal panel, and feeds the escalation helper
- [x] #3 The output retry count is a runaway level; a test with a model that repeats the same answer 30 times after rejections shows the turn ends by the runaway rule, and a model that follows the instruction ends ok without any count
- [x] #4 DetectLoops does not treat verifier rejections as repeated answers (or the interaction is tested and documented)
- [x] #5 Docs and a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. goal.py verify: drop ctx.retry/last logic. Accept only in a recorded state: goal done, blocked in this turn, progress or goal set/accepted, all open milestones waiting, a claim judged in this turn (accepted or rejected), escalated goal with a filed operator request, plan tools off. Otherwise reject; each gap ends with one shared text that names the ways out (complete a milestone, wait_for_milestone, report_blocked, claim_goal_done).
2. report_blocked tool (always in tools(), refuses when no goal state permits). GoalFile.blocked record (reason, at, turn) with default None; history event blocked; clears on progress or a fresh distil. Minimal escalate(goal, reason) in goal.py that records an escalation event only (no status flip); TASK-109 to reconcile.
3. GOAL_RETRIES -> about 50, runaway only; rewrite comment. A verifier runaway (retries exhausted after a rejection, or the DetectLoops hard stop after a rejection) counts as an idle turn, so a model that ignores the instruction still escalates; record a runaway event.
4. DetectLoops: test which rule ends a model that repeats one answer; expect the hard stop at 12 equal answers (repeated text in a goal turn comes only from verifier rejections). Take the tested-and-documented branch of AC4 if so.
5. Tests: unit (goal) and turn tests (conversation): 30-repeat runaway, varied text to 50, comply after one rejection ends ok, report_blocked never reaches HA or a store; update the tests that assumed one nudge then ok.
6. Docs: api.md (blocked, events, idle turn), design-code-first 11.2, TASK-100 ADR note; frontend goal panel shows blocked reason; changes/TASK-118.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Builder notes (TASK-118):
- goal.py verify reads no retry count. It accepts only in a turn-end state: goal done; a claim judged in the turn (accepted, rejected or verify_failed; a rejection goes back once with CLAIM_JUDGED, then the next answer ends the turn); report_blocked in the turn; escalated goal with a filed operator request; progress or goal set/accepted; each open milestone waits; plan tools off. Otherwise it rejects; NUDGE/DISTIL/ESCALATE gaps each name the ways out (WAYS_OUT, DISTIL_WAYS_OUT, ESCALATE_WAYS_OUT). A pending claim is judged before the blocker check.
- report_blocked(reason): new goal tool, always offered (prompt cache). Refuses with no goal, a stale goal, a done goal or an empty reason. Writes GoalFile.blocked (reason, at, turn; default None, old files load) and calls escalate(). blocked clears on milestone progress, a fresh distil, or the end of an escalation; a revision keeps it. Prompt and goal panel show it.
- escalate(goal, reason, *, at, turn) in goal.py is a MINIMAL STAND-IN: escalate() was not in impl2. It only records an 'escalation' event; it does not change the goal status. Lead: reconcile with the TASK-109 helper. Goal-file protection was not touched.
- GOAL_RETRIES 3 -> 50, runaway only. A runaway (output retries exhausted, or the DetectLoops hard stop) after a verifier rejection ends the turn not ok, records a 'runaway' event and counts as an idle turn (decision: else a model that ignores the verifier would never escalate). conversation.py passes runaway=isinstance(err, LoopDetectedError); GoalState marks exhaustion itself at ctx.retry >= max_retries.
- AC4 reading: tested-and-documented branch. In a goal turn only a verifier rejection makes a final answer recur, so DetectLoops repeated_text (nudge at 3, stop at 12) counts rejections of one answer. Test: a model repeating one answer ends by LoopDetectedError after 12 requests (11 rejections); a model varying its answer ends by 'Exceeded maximum output retries (50)' after 51 requests; a model that complies after 1 or 30 rejections ends ok. Documented in capabilities.py, design-code-first 11.2, the ADR. The description's 'must not count' is worded more strongly than AC4; no custom filtering added.
- Consequence to note: chat-only turns with an open goal also need a turn-end state now (the chat preamble already tells the agent to go on with the goal).
- Tests touched: test_code_goal, test_code_conversation, test_code_capabilities, test_code_memory, test_code_cache_compaction, test_code_instruction_state, test_tool_names_fixture (tests whose fake model never distils now get a done goal). frontend npm run check passes.
- Pre-existing failure, not from this task: test_code_memory::test_a_long_turn_fits_in_the_default_tool_call_limit fails with the same LoopDetectedError (12 advisor calls) on the unchanged base.

Follow-up (builder): added a route test (test_code_transcript::test_the_goal_route_shows_a_reported_blocker): a report_blocked turn reaches GET conversation/goal as goal.blocked; the route dumps the whole goal file. Updated the goal_stall_turns docstring in agents/definition.py.
Waker finding (no change made): a runaway turn ends 'failed'. _requeue puts its chat messages and request decisions back, and the next tick (30 s) retries, up to MAX_REQUEUES=20 failed turns in a row; a failed turn gets no goal follow-up. A turn with only schedule/event reasons is not requeued. Worst case per stalled chat message: about 20 x 51 requests. Each runaway also adds an idle turn, so the goal escalates after goal_stall_turns (6) runaways, and from then on the verifier asks only for the operator request or a blocker.
Chat consequence for the lead: with an open goal and no progress available, the cheapest way to end a chat turn is report_blocked. Each such turn with no progress counts as an idle turn, so chat traffic alone can escalate a goal after goal_stall_turns messages. Lead decision whether that is acceptable.

Lead decision applied: answer turns. A turn woken by chat, request_decision, error, invalid_result or attention (ANSWER_REASONS in goal.py) ends ok at its answer with no turn-end state and adds no idle turn; a claim made in it is still judged. Schedule, resume (goal follow-up) and commit_reminder alone keep the turn-end rule; commit_reminder is excluded because it attaches to any turn. The test rig's default wake is a chat message, so the goal tests now use rig.goal_turn (a scheduled wake). New test: test_a_chat_question_with_an_open_goal_ends_at_its_answer. Merged impl2; the long-turn test now passes.

Review fixes (findings in review118):
1. claim_goal_done refuses a claim in the turn of a rejection (rejected_now), like set_goal. CLAIM_JUDGED now says to end the turn and claim again in the next turn. So the judge runs at most once after a rejection in a turn, and the verifier cannot loop an answer turn. Test: test_a_second_claim_in_the_turn_of_a_rejection_is_refused (judge runs once, one refusal, events claimed+rejected). Design doc line fixed.
2. Distil turns: report_blocked now works with no goal file and writes a placeholder goal file (text '', status stale, current operator hash, blocker; takes the carry of an unreadable file). A distil turn that ends with a blocker (not an answer turn) or by a runaway adds one idle turn to the placeholder or the stale goal, with a runaway event; at goal_stall_turns it escalates with the current hash and distil_pending=True, so the escalation holds and its end asks for a distil again. A successful distil resets the idle count. Prompt, instructions, judge focus and panel treat an empty text as no goal yet. Tests: test_a_distil_turn_that_cannot_distil_counts_and_escalates (all set_goal calls refused), test_report_blocked_works_in_a_distil_turn, unit tests. test_a_criterion_must_quote_the_operator_instructions now expects the placeholder instead of no file. Docs: design 11.2, api.md (placeholder, distil_pending), changes fragment.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Turns end only in a recorded state (progress, all waiting, report_blocked, a judged claim, escalation with a request); answer turns (chat, decision, error, attention) end at their first answer with no idle count; one judged claim per turn; report_blocked also works in a distil turn; output retries 50 as a runaway limit. Review: approve, two should-fix fixed. Full check 4209 + 525 passed. Released in 0.5.21.
<!-- SECTION:FINAL_SUMMARY:END -->
