---
id: TASK-166
title: 'UI: separate the plan from the goal'
status: To Do
assignee: []
created_date: '2026-12-06 02:03'
labels:
  - frontend
  - code-agents
dependencies: []
priority: medium
ordinal: 209000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants the plan and the goal shown apart in the UI, and named 'plan' and 'goal' every time. Today the /goal view shows the goal and the plan steps as 'milestones', the step group 'plan' also holds the goal tools (set_goal, claim_goal_done), and the help texts mix 'milestone', 'plan' and 'task list'. The plan (.hagent/plan.json, Planning capability) can exist with the goal capability off. The agent-facing tool names and the stored file fields (wait_for_milestone, waits[].milestone) can stay; this task changes what the operator sees.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The /goal view shows only the goal: text, criteria, status, verdicts, blocker, history. It shows no plan steps.
- [ ] #2 A new /plan view (slash command) shows the plan steps with their status and waits, and works when the goal capability is off.
- [ ] #3 A plan route (GET api/agents/{id}/conversation/plan) gives the plan steps, progress, waits and capabilities.planning; docs/api.md documents it.
- [ ] #4 The chat step groups split goal tools from plan tools: separate group labels and summaries.
- [ ] #5 No UI text uses 'milestone'. Plan items are 'plan steps'. The help texts (Planning, Goal, goal_stall_turns, the views) use 'plan' and 'goal' consistently, and the Planning help no longer says the plan lasts one turn.
- [ ] #6 Tests cover the new view, the route and the split groups; a changelog fragment exists.
<!-- AC:END -->
