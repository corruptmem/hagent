---
id: TASK-297.4
title: >-
  Default agent: a meter in each model call, and context edits that apply at
  once
status: In Progress
assignee: []
created_date: '2026-12-31 03:12'
labels: []
dependencies: []
parent_task_id: TASK-297
priority: high
type: feature
ordinal: 552000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent does not know its context size, its cost or the time in a turn. A change of its context file has no effect in the turn and is lost at its end. Each model call gets a short meter as its last part, after the cache point. It is never stored in the history. The agent can edit the context file, and the next model call uses it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each model call ends with a meter: turn number, model, turn start, current time, cost of today against the budget, cost of the turn, tokens of the messages, size of the context window, cached tokens of the last call; an unknown value shows as unknown
- [ ] #2 The meter is after the cache point and not in the saved history; tests of the Anthropic and OpenAI requests prove that the prefix before it stays the same between calls
- [ ] #3 An edit of the context file in a turn applies at the next model call, with no loss of the messages since then
- [ ] #4 An edit that does not parse or breaks a tool call pair changes nothing, and the agent gets the reason
- [ ] #5 A command lists the parts of the context with their size, so that the agent can choose what to shorten
- [ ] #6 The automatic compaction still works as the last guard, with the context window of the model in mind
<!-- AC:END -->
