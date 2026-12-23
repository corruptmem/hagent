---
id: TASK-166
title: 'UI: separate the plan from the goal'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 02:03'
updated_date: '2026-12-06 02:27'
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
- [x] #1 A new /plan view (slash command) shows the plan steps with their status and waits, and works when the goal capability is off.
- [x] #2 A plan route (GET api/agents/{id}/conversation/plan) gives the plan steps, progress, waits and capabilities.planning; docs/api.md documents it.
- [x] #3 The chat step groups split goal tools from plan tools: separate group labels and summaries.
- [x] #4 No UI text uses 'milestone'. Plan items are 'plan steps'. The help texts (Planning, Goal, goal_stall_turns, the views) use 'plan' and 'goal' consistently, and the Planning help no longer says the plan lasts one turn.
- [x] #5 Tests cover the new view, the route and the split groups; a changelog fragment exists.
- [x] #6 The /goal view shows only the goal: text, criteria, status, verdicts and blocker (it had no history list before; none added). It shows no plan steps.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: add GET api/agents/{id}/conversation/plan in code/transcript.py (steps with id, content, status, wait; progress; enabled = capabilities.planning; turn_numbers). Waits come from goal.json and join on the step content. Works with the goal capability off. Keep milestones/progress on the goal route.
2. Change the stall reason text to 'no plan step completed in N turns' (operator-facing pin and goal view; not an agent prompt).
3. Front end: PlanView type and query; Plan.tsx view; /plan slash command; the goal view drops the plan steps and the count.
4. Split the tool group plan into goal (set_goal, claim_goal_done, report_blocked) and plan (plan tools, wait_for_milestone) in toolNames.ts and stepGroups.ts.
5. help.ts: remove every 'milestone'; fix the Planning, Goal, goal_stall_turns, views and notes texts; add a test that no help text says 'milestone'.
6. Tests (route, views, groups), docs/api.md, docs/design*.md if needed, changes/TASK-166.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. Back end: GET api/agents/{id}/conversation/plan in code/transcript.py; waits join from goal.json on the exact step text; completed or cancelled steps get no wait. The goal route keeps milestones/progress. Stall reason text is now 'no plan step completed in N turns' (operator pin and goal view; not an agent prompt).
Tool groups: set_goal, claim_goal_done and report_blocked go to the goal group (a blocker escalated the goal). wait_for_milestone stays in the plan group (a wait marks one plan step); its label is 'Mark plan step waiting'.
Front end: Plan.tsx (/plan view, count in its header), goal view without plan steps, help texts without 'milestone', goal_stall_turns help corrected (report_blocked removed by TASK-86; pin replies end an escalation; no idle count with Planning off).
Tests: plan route (steps, waits, turn numbers, goal off, planning off, pipeline, other agent), Plan.test.tsx, views.test.ts, split groups in toolNames/stepGroups tests, help test that no text says milestone.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Split the plan from the goal in the UI. New GET api/agents/{id}/conversation/plan route and /plan view (steps, status, waits, count; works with the goal off). /goal shows only the goal. Step groups split into 'goal' and 'plan'. No UI text says 'milestone'; help texts fixed (Planning persists across turns). Review fixes: old stall reasons shown as 'no plan step completed in N turns'; wait marks hidden when the goal is off. Agent-facing names (wait_for_milestone, prompts) unchanged. Full check passed after merge.
<!-- SECTION:FINAL_SUMMARY:END -->
