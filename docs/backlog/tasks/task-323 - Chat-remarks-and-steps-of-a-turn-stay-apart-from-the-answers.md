---
id: TASK-323
title: 'Chat: remarks and steps of a turn stay apart from the answers'
status: In Progress
assignee: []
created_date: '2027-01-01 18:59'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 585000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The texts that a model writes before its tool calls look the same as its answers, so the chat reads like internal output. hagent knows which ones they are (interim messages).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 While the agent works, the chat shows only the newest remark, small and muted, at the working line
- [ ] #2 After the turn, the remarks and the steps are folded into one line with the time and the number of steps; a person can open it and sees them in the order of the work
- [ ] #3 Answers, panels, views, pictures, questions and notices stay as normal messages at their place
- [ ] #4 When the API labels a text as commentary or final answer, the default agent uses the label; else a text with a tool call is a remark
- [ ] #5 The instructions tell the agent to write a remark only when it says something new, and to put what the person needs into the answer
<!-- AC:END -->
