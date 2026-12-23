---
id: TASK-80.1
title: Operator goal for a code agent with a plan verifier
status: Done
assignee:
  - '@builder'
created_date: '2026-11-30 23:59'
updated_date: '2026-12-01 11:26'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-80
priority: high
ordinal: 120000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An operator sets an optional goal for a code agent (turns.goal). The harness Goal capability states it in the turn instructions. Its verify callable uses the plan of the harness Planning capability: a final answer with no plan or with open plan steps goes back to the model with the list of open steps. The plan persists in the brain folder (.hagent/plan.json), so the next turn sees it. With a goal, the framing changes: handle the wake reasons, then keep working on the goal; the final text is a progress report. Without a goal, the framing and the behaviour stay as today.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An operator can set turns.goal; empty keeps the behaviour of today
- [x] #2 With a goal and the planning capability on, the Goal verifier rejects a final answer while the plan has no steps or open steps; the rejection lists the open steps; the output retries bound it
- [x] #3 The plan persists in .hagent/plan.json and the next turn sees it
- [x] #4 With a goal, the preamble and the goal text say: handle the wake reasons, then keep working on the goal; the final text is a progress report. Without a goal, the text is as today. A test checks the instruction text for both cases
- [x] #5 docs/design-code-first.md, docs/api.md, the frontend form, help and fixture describe turns.goal
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. definition: TurnLimits.goal (text, empty default); frontend form, help, types, fixture; docs/api.md.
2. capabilities: with a goal, Goal(goal=goal text, verify=plan check) and Planning(store=the turn plan store); without, as today. Output retries 3 with a goal.
3. conversation: preamble with the goal framing for a goal; load .hagent/plan.json into an InMemoryPlanStore at turn start, write it back before the brain commit.
4. Tests: verifier, plan persistence across turns, instruction text with and without goal.
5. Docs (design 11.2, 19.1; api), CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Choices:
- Plan store: the brain folder (.hagent/plan.json) loaded into the harness InMemoryPlanStore at turn start and written back before the brain commit, for every turn with the planning capability (not only goal turns). Not SqlitePlanStore or an app DB table: the repository holds the full brain, so git versions the plan with each turn; one turn runs at a time per agent, so load/write loses no change.
- Verifier: the plan (deterministic, no model cost), not a judge. No plan or open steps (pending, in_progress, blocked) = goal not met. Output retries 3 with a goal.
- Goal source: operator turns.goal wins; else [goal] of the last valid agent.toml; done=true is honoured only when the plan has no open steps.
- Framing: preamble(goal=True) swaps the chat rule; GOAL_FRAME states handle wake reasons, then keep working; final text = progress report. Harness Coder autonomy guidance not reused: private module, written for a general software agent.
- TrajectoryJudge gets a goal-aware review focus (goal + plan); it stays advisory.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after three reviews (review80/findings*.md). Goal turns with a plan verifier (self-reported plan, documented); no per-turn limits; wake reasons join running turns; stopped turns resume from the last safe step with unresolved and ran HA writes listed; turning an agent or code_agents off cancels its turn. Follow-up: operator stop-turn action.
<!-- SECTION:FINAL_SUMMARY:END -->
