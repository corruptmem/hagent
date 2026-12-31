---
id: TASK-297.4
title: >-
  Default agent: a meter in each model call, and context edits that apply at
  once
status: Done
assignee: []
created_date: '2026-12-31 03:12'
updated_date: '2026-12-31 06:11'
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
- [x] #1 Each model call ends with a meter: turn number, model, turn start, current time, cost of today against the budget, cost of the turn, tokens of the messages, size of the context window, cached tokens of the last call; an unknown value shows as unknown
- [x] #2 The meter is after the cache point and not in the saved history; tests of the Anthropic and OpenAI requests prove that the prefix before it stays the same between calls
- [x] #3 An edit of the context file in a turn applies at the next model call, with no loss of the messages since then
- [x] #4 An edit that does not parse or breaks a tool call pair changes nothing, and the agent gets the reason
- [x] #5 A command lists the parts of the context with their size, so that the agent can choose what to shorten
- [x] #6 The automatic compaction still works as the last guard, with the context window of the model in mind
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each model call of a turn ends with a meter that is not in the saved history. The agent edits a copy of its context. An edit becomes the history only after the provider answered a call with it, so a bad edit, a crash or a refusal keeps the old history. Three reviews. Real runs: 16,600 to 8,600 and 20,000 to 9,700 tokens. Landed as 3df3f189. Not checked: a real Anthropic model.
<!-- SECTION:FINAL_SUMMARY:END -->
