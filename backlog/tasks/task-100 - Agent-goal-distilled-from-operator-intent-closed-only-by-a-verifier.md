---
id: TASK-100
title: 'Agent goal distilled from operator intent, closed only by a verifier'
status: To Do
assignee: []
created_date: '2026-12-02 00:32'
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
- [ ] #1 The goal (text, done criteria, each criterion citing the part of the operator instructions it serves, status, history) lives in .hagent/goal.json; the file tools and shell refuse writes to it, like other app-owned files; the agent sets or revises it only through a goal tool
- [ ] #2 A change of the operator instructions marks the goal stale; the next turn must distil it again before other goal work
- [ ] #3 Only the verifier marks the goal done: the agent claims done with evidence through a tool; a judge model (side purpose, metered, budget-checked) checks each criterion against the operator instructions and the repository evidence and records a verdict with reasons; a rejection goes back to the agent; the agent has no way to set done
- [ ] #4 The plan holds the goal milestones and persists across turns; the turn check uses progress on the goal (milestones) instead of an empty plan; after N turns with no milestone progress the agent must raise an attention request to the operator instead of continuing
- [ ] #5 turns.goal and the [goal] table of agent.toml are removed, with a migration that keeps old definitions and files valid (ignored with a note); the live agents re-distil their goals from their operator instructions at the next turn
- [ ] #6 The UI shows the goal, its criteria, verdicts and milestone progress
- [ ] #7 An ADR in docs/decisions records the decision and that it supersedes the goal source and check of TASK-80; design-code-first, api.md, help text and a changes/ fragment are updated
- [ ] #8 Tests with fake models cover: goal set via tool, direct write refused, stale after instruction change, done claim accepted and rejected by the verifier, no-progress escalation, migration of the old fields
<!-- AC:END -->
