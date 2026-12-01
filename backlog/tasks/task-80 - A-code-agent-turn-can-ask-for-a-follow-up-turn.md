---
id: TASK-80
title: A code agent with a goal keeps working until the goal is met
status: In Progress
assignee:
  - '@builder'
created_date: '2026-11-30 23:52'
updated_date: '2026-12-01 00:24'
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
- [ ] #1 TASK-80.1 to TASK-80.4 are done
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Build the subtasks in order: 80.1 goal and verifier, 80.2 removal of the per-turn stop limits, 80.3 wake reasons into a running turn, 80.4 resume of a stopped turn. One commit for each.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
All four subtasks landed in two commits on task-80 (deb74ea, a05b3c2), not one per subtask: their changes share the same files (definition, conversation, waker, wakes, docs, frontend). The first commit message lists each subtask.
<!-- SECTION:NOTES:END -->
