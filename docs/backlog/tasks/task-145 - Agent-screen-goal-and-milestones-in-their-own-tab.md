---
id: TASK-145
title: 'Agent screen: goal and milestones in their own tab'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 12:45'
updated_date: '2026-12-04 12:56'
labels:
  - frontend
dependencies: []
priority: medium
ordinal: 188000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants the goal, its criteria and the milestones of a code agent in a separate tab of the agent screen, not mixed into the current view. Move the existing goal and milestone display to a new tab; keep the data and API unchanged.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The agent screen of a code agent has a Goal tab with the goal, criteria, status, claim and milestones
- [x] #2 The goal and milestone display no longer appears in the previous place; a short status line or link there may remain if it helps
- [x] #3 Agents without a goal show an empty state in the tab; pipeline agents do not get the tab
- [x] #4 The tab works on a phone-width screen and follows frontend/README.md; npm run check passes for touched tests
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. agentTabs.ts: add the goal path, the Goal tab in the Talk group after Chat, and add it to CODE_ONLY_TABS.
2. New screen GoalTab (src/screens/chat/GoalTab.tsx): waits for the agent kind; a pipeline agent opens the definition. Loads the goal with the newest turn version from the transcript head query. Shows an empty state when the goal is off or not set yet.
3. Goal.tsx: GoalDetails renders an open section (no details element) for the tab; add GoalLine, a one-line status with a link to the tab.
4. Transcript.tsx: replace GoalPanel with GoalLine.
5. router.tsx: add the /goal route.
6. Tests: Goal.test.tsx, CodeAgentScreen.test.tsx (tab list, pipeline redirect); README agent view navigation; changes/TASK-145.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented as planned. GoalPanel (the tab body) takes the goal version from the transcript head query, so the goal loads again when a turn ends. GoalDetails is now an open section, not a collapsed details element. GoalLine in the chat shows the status chips and the milestone count, with an Open goal link. turnVersion moved to api/transcript.ts. The Goal intro and the help text of goal_stall_turns name the Goal tab. Checks: tsc, eslint and prettier on touched files; vitest GoalTab, Goal, CodeAgentScreen, Transcript, format and help tests pass (48 tests). The full check did not run.

Lead: review approved with should-fix (keepPreviousData, reload test); fixed in 90100d05; the new test fails without the fix. Chat screen tests 89/89 after merge.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code agents have a Goal tab (goal, criteria, status, claim, milestones, resume); the chat keeps a one-line goal status with a link. Verified by GoalTab tests, an independent review and the chat screen tests.
<!-- SECTION:FINAL_SUMMARY:END -->
