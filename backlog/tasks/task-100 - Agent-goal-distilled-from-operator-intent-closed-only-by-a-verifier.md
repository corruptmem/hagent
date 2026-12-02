---
id: TASK-100
title: 'Agent goal distilled from operator intent, closed only by a verifier'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-02 00:32'
updated_date: '2026-12-02 02:07'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 143000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision (2026-12-02): a goal is an agent planning artefact distilled from the operator's intent (the operator instructions, OPERATOR.md). There is no operator goal. The agent cannot edit the goal file directly and cannot mark the goal done: only the verifier can. Today (TASK-80) the goal comes from turns.goal or the agent's own [goal] in agent.toml, the agent can set [goal].done itself, and the turn check (PlanVerifier) only counts open steps of a plan that the agent rewrites each turn, so live agents close a 3-step plan every hour and never move towards completion. TrajectoryJudge is told not to judge whether the goal is met.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The goal (text, done criteria, each criterion citing the part of the operator instructions it serves, status, history) lives in .hagent/goal.json; the file tools and shell refuse writes to it, like other app-owned files; the agent sets or revises it only through a goal tool
- [x] #2 A change of the operator instructions marks the goal stale; the next turn must distil it again before other goal work
- [x] #3 Only the verifier marks the goal done: the agent claims done with evidence through a tool; a judge model (side purpose, metered, budget-checked) checks each criterion against the operator instructions and the repository evidence and records a verdict with reasons; a rejection goes back to the agent; the agent has no way to set done
- [x] #4 The plan holds the goal milestones and persists across turns; the turn check uses progress on the goal (milestones) instead of an empty plan; after N turns with no milestone progress the agent must raise an attention request to the operator instead of continuing
- [x] #5 turns.goal and the [goal] table of agent.toml are removed, with a migration that keeps old definitions and files valid (ignored with a note); the live agents re-distil their goals from their operator instructions at the next turn
- [x] #6 The UI shows the goal, its criteria, verdicts and milestone progress
- [x] #7 An ADR in docs/decisions records the decision and that it supersedes the goal source and check of TASK-80; design-code-first, api.md, help text and a changes/ fragment are updated
- [x] #8 Tests with fake models cover: goal set via tool, direct write refused, stale after instruction change, done claim accepted and rejected by the verifier, no-progress escalation, migration of the old fields
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. repos/brain.py: GOAL_FILE (.hagent/goal.json) with read_goal/write_goal like the plan (atomic, size cap). Brain path rules already refuse file tool, restore and shell writes.
2. code/goal.py: GoalFile model (text, criteria [id, text, cites], operator_sha, status active|stale|done|escalated, claim, verdicts, history, idle_turns). Tools set_goal (cites must be verbatim operator text) and claim_goal_done (evidence and repository paths per criterion). Stale = operator_sha differs from the current OPERATOR.md text. A missing goal with operator text = must distil.
3. Verifier = verify of the harness Goal capability (lead note): distil first; escalated -> needs a pending requests/OPERATOR.md filed after escalation; a claim -> judge agent on the side model (purpose code_goal_verify, metered, budget-checked) gets operator text, goal, criteria, the claim and the cited files read by the app; records the verdict; all met -> done. No claim and no milestone progress -> one nudge. Last output retry accepts the answer as a progress report.
4. Turn check: milestone progress = a plan step present at turn start is completed, or the goal became done. Adding, rewording or cancelling steps does not count. After turns.goal_stall_turns ok goal turns without progress the app sets escalated; no goal follow-up turns while escalated; a request decision or an instruction change resets it.
5. Remove turns.goal (REMOVED_TURN_FIELDS) and [goal] of agent.toml (popped before validation, with a note in the parse result); old stored declarations ignore goal.
6. API: goal in the agent/conversation read route; UI panel: goal, criteria, verdicts, milestone progress.
7. ADR, design-code-first 6/11.1/11.2/19.1, api.md, help text, changes/TASK-100.md.
8. Tests with fake models for AC#8.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-100 (commits 5462560, 2d97af8, 063dfa7, 1852e5b).

Goal mechanism (lead note): the harness Goal capability stays. Goal(goal=<goal text and criteria from .hagent/goal.json>, verify=GoalState.verify) replaces Goal(verify=PlanVerifier). Code: app/src/hagent_app/code/goal.py.
- set_goal: criteria need a verbatim quote of OPERATOR.md (case and white space ignored). Distil from none, stale or done counts as progress; a revision of an open goal keeps the idle count.
- claim_goal_done: records the claim. The verifier runs the judge at the final answer: a Pydantic AI agent with structured output on the summary model, purpose code_goal_verify (metered; BudgetExceededError is a ProviderError, not a ModelAPIError, so a budget stop ends the turn). The app reads the evidence files itself (20 KB each, 80 KB total). Accepted only when every criterion is met and the goal is faithful.
- Stale: the goal stores sha256 of the operator instructions; a mismatch at turn start marks it stale; the verifier rejects until set_goal, and claim_goal_done refuses.
- Turn check: milestone progress = a plan step that existed (not completed) at turn start is completed. No claim and no progress: one nudge. After turns.goal_stall_turns (default 6) idle ok turns: escalated, no follow-up turns, the verifier requires a new operator-kind code_requests row. Only an operator-kind request decision, or an instruction change, ends it.

Where no built-in fits, and why:
- TrajectoryJudge: no verdict for each criterion and cannot reject a final answer, so it stays an adviser (its focus now names the goal and the criteria).
- The harness has no judge verifier for Goal, so goal.py runs its own Pydantic AI agent with output_type JudgeOutput.
- Escalation reuses requests/OPERATOR.md: code_requests.kind has a CHECK constraint (core, operator, packages); a new kind needs a table rebuild and UI. The existing attention wake reason goes from the entry function to the LLM, not to the operator.
- The goal tools are plain function tools, not hagent executor tools: they touch only .hagent/goal.json (a brain path), never HA or a store. A test proves a goal turn sends no HA command and no store call.

Migration: no SQL migration. TurnLimits drops turns.goal at load (REMOVED_TURN_FIELDS), so old definitions load and the next save leaves it out. agent_toml drops [goal] before validation and Declarations.notes adds a note line to the agent_toml_applied event of a new file hash; Declarations.from_data ignores a stored goal.

UI: GET api/agents/{id}/conversation/goal; GoalPanel in the chat screen; DefinitionForm loses turns.goal and gets turns.goal_stall_turns.

Open points for the lead:
- Schedule, chat and error turns count as idle turns too. A goal that waits for outside data on an hourly schedule escalates after about 6 h, and again after each decision: possibly a steady flow of OPERATOR.md requests.
- A live agent with an unchanged agent.toml gets no [goal] note (no new file hash). The preamble and the distil request tell it anyway.
- Tests run: touched tests only (475 passed), frontend tsc, eslint and the touched vitest files. The full check did not run.

Lead decisions (2026-12-02), implemented:
1. Idle turn = an ok turn in which the goal loop ran (the verifier checked a final answer) and the agent had goal work it could do. wait_for_milestone(milestone, reason) marks an open plan step as waiting for time or outside data; an empty reason ends the mark; marks drop when the step is no longer open. While each open milestone waits, turns do not count and get no nudge. turns.goal_stall_turns stays 6.
2. Escalation through requests/OPERATOR.md stays for now. Follow-up: TASK-86 (asynchronous operator questions) should replace it with a question that needs no change of the instructions.
3. The [goal] note gap is accepted.
4. Every refusal of an agent write to .hagent/goal.json goes through brain.refuses_agent_write / refuses_agent_write_parts (executor tree_tools, RepoFiles backend, git restore) and brain.APP_OWNED_PATTERNS (harness read-only patterns). The shell side is the read-only bind of .hagent in the worker and its absence from test copies. TASK-109 swaps the helper and must keep GOAL_FILE refused.
Also fixed test_code_memory every-capability test (it needed a done goal since commit 5462560). Touched tests: 696 passed (incl. tree, git, file, request and memory tests).

Review fixes (commit 0f19295):
- S1: set_goal refuses a change of the criteria in the turn of a rejection (a text-only change passes). GoalFile keeps first_criteria (criteria of the last distil) and rejected (criteria and verdict of the last rejected claim); a revision carries both, a fresh distil and done clear them. The judge prompt shows both in data frames, and JUDGE_INSTRUCTIONS say that a criterion dropped or weakened after a not-met verdict is not faithful. The revised event detail holds the old criteria.
- S2: claim_goal_done takes at most 20 evidence entries and paths of at most 500 characters (schema and method). brain.write_goal raises over MAX_GOAL_BYTES; the tools pre-check and return Refused; save() first drops the oldest history and verdicts. An unreadable goal file (brain.goal_present) keeps its status, idle count and request count when the JSON gives them; else it counts as escalated (fail closed). The new goal of set_goal keeps that state.
- S3: with planning off, the verifier gives no nudge and end() counts no idle turn; the prompt leaves out the idle line. api.md capabilities.planning states it.
- S4: tests for judge ModelAPIError, malformed output, budget stop (claim stays in the file, turn held) and closing-tag injection in evidence text, file body and path attribute.
- N2: the prompt and the goal panel show since when a milestone waits; a new reason keeps the first time and turn.
- N3: api.md escalation end (operator-kind decision only) and the fixed limit of 5 goal follow-ups.
Open for the lead: set_goal does not carry waits or an open claim across a revision (older behaviour, not changed). Tests: touched files only (test_code_goal, _conversation, _brain, _capabilities, _transcript, _memory: 260 passed; changelog test) and npm run check (481 passed). The full check did not run.

Lead decision on revision (commit 00ed169): set_goal keeps the wait marks of still-open milestones on a revision and drops an open claim, with a note in the revised event. Merged impl2 (04531e8): agent_toml keeps TASK-108 required_outputs and the [goal] notes; the chat, transcript.ts and help.ts keep TASK-104 (no new conversation button) plus the goal panel and route; DefinitionForm stays deleted (TASK-105) and the definition view rows drop turns.goal. Touched tests after the merge: 513 passed; npm run check 517 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The agent distils its goal from the operator instructions with set_goal into .hagent/goal.json (criteria quote OPERATOR.md; agent writes refused by every path); stale after an instruction change; only a judge verifier on the summary model marks done (claim_goal_done with evidence; metered, budget-checked; sees earlier criteria and rejected verdicts; same-turn weakening refused); milestones persist across turns; stall counting with wait marks (time shown), escalation after 6 stalled turns via requests/OPERATOR.md; turns.goal and [goal] removed with compatibility; goal panel in the chat. Pydantic AI Goal capability keeps the loop. ADR added. Review: approve; S1-S4, N2, N3 fixed. Full check 4167 + 517 passed. Released in 0.5.18.
<!-- SECTION:FINAL_SUMMARY:END -->
