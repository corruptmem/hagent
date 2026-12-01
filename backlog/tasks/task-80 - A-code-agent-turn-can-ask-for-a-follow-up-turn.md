---
id: TASK-80
title: A code agent with a goal keeps working until the goal is met
status: Done
assignee:
  - '@builder'
created_date: '2026-11-30 23:52'
updated_date: '2026-12-01 11:27'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 119000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A conversation turn of a code agent ends when the model gives its final answer. An agent with a long goal therefore stops after a few minutes and waits for its next wake reason.

Operator decisions (2026-11-30, lead briefs v2 and v3):
- Use harness features first.
- An optional operator goal (turns.goal). The harness Goal capability with a real verifier keeps the turn working until the goal check accepts. Without a goal, a turn ends at its final answer as today.
- A limit that ends a turn and then starts another turn has no point. So code turns have no per-turn stop limits (max_minutes, max_tokens, max_tool_calls, turns_per_day). The daily agent budget, the installation budget, DetectLoops, compaction and the error and attention limits stay.
- A long turn must not block new wake reasons: they reach the running turn before its next model request.
- The only cross-turn continuation: a turn that something outside the agent stopped (an app stop or crash, a budget stop) resumes from its last safe step (StepPersistence).

The work is split into ordered subtasks TASK-80.1 to TASK-80.4.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 TASK-80.1 to TASK-80.4 are done
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Build the subtasks in order: 80.1 goal and verifier, 80.2 removal of the per-turn stop limits, 80.3 wake reasons into a running turn, 80.4 resume of a stopped turn. One commit for each.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
All four subtasks landed in two commits on task-80 (deb74ea, a05b3c2), not one per subtask: their changes share the same files (definition, conversation, waker, wakes, docs, frontend). The first commit message lists each subtask.

Review fixes (review80, lead decisions):
- B1: the hard-stop DetectLoops sets stream_detector=None and repeated_parallel_call_threshold=None. A loop in one response gets the nudge only.
- B2: at the last output retry the PlanVerifier accepts. The turn ends ok with its last answer as the progress report. TurnOutcome.goal ('open' or 'blocked') and progress carry the state. An open goal adds the resume reason with cause 'goal' and the next turn starts at once. Only blocked steps: no follow-up. After MAX_GOAL_IDLE (3) goal turns in a row without a plan change, no follow-up.
- B3: Waker.stop_turn / stop_turns cancel the running turn when the agent goes off (update event with enabled false) or is deleted, or code_agents goes off. No resume. The shadow check fails closed for a turned-off agent.
- B4: each write call marks itself with annotate_tool_effect (key '<run>:<tool_call_id>', summary with the arguments). A resumed turn lists list_unresolved_tool_effects of the stopped run in its resume block. A cancelled turn now stores its trace of tool calls.
- S2: the cancel path requeues from the stored turn wake, not from the in-memory copy.
- S1, S5: docs state that the plan is self-reported and that planning off gives no check; the budget cause names the agent or the installation budget.
- N4, N6, N7: held text; stale plan temp files are removed at read and write; test comment fixed.
- Follow-up (out of scope): an operator 'stop turn' action in the API and UI that stops a running turn with no resume.

- B2 change after a test run: pydantic-ai-harness accepts the blocked status only for a step with depends_on (write_plan rejects it otherwise, also with enable_subtasks). So the goal logic has no blocked state. TurnOutcome.goal is 'open' or None. The bound is now: a goal follow-up comes at once only when the turn changed its plan (progress). A turn without a plan change adds no follow-up; the goal waits for the next wake reason. MAX_GOAL_IDLE is gone; attempt counts the goal turns in a row, and the daily budgets bound a chain. A step that waits for time or outside data stays pending.

Review round 2 (findings-2.md):
- Merged impl2 (TASK-67, 77, 78, 85). conversation.py keeps WakeInbox, PlanSaver and the TASK-77 retries; CHANGELOG keeps every entry.
- B2-R1: plan_progress counts only more closed steps (completed or cancelled) or a step with new content. New step IDs, active_form and status changes back and forth do not count. MAX_GOAL_FOLLOW_UPS = 5: after 5 follow-up turns in a row the goal waits for the next other reason.
- B4-R1: the resume also lists write calls of the stopped run whose result the resumed history lacks (stored tool calls vs. tool returns, get_tool_effect status completed or failed) as 'ran'. RAN_TEXT explains them.
- S-R1: stop_turn takes the state lock; maybe_start checks code_agents again under the lock and reads the agent again in the take transaction.
- S-R2: _run marks the turn 'ending' before _end; stop_turn then waits and does not cancel. maybe_start and the end of _run reset stop.
- S-R3: the cancel path removes only the dropped chat IDs of its own turn.
- S-R4: _resume keeps 'earlier' stopped turn IDs (at most MAX_RESUMES); _unresolved reads each of them.
- N-R9 (goal.met true at the last retry in the harness span) is not changed.

- Review round 3, S3-1: stop_turns calls stop_turn for each agent with a state, not only the running ones. The lock then waits for a start in progress, so code_agents off also stops a turn that starts at that time. Test added.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after three reviews (review80/findings*.md). Goal turns with a plan verifier (self-reported plan, documented); no per-turn limits; wake reasons join running turns; stopped turns resume from the last safe step with unresolved and ran HA writes listed; turning an agent or code_agents off cancels its turn. Follow-up: operator stop-turn action.
<!-- SECTION:FINAL_SUMMARY:END -->
