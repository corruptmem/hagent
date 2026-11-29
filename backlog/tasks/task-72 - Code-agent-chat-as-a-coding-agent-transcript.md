---
id: TASK-72
title: Code agent chat as a coding-agent transcript
status: To Do
assignee: []
created_date: '2026-11-29 23:56'
labels:
  - code-first
  - frontend
dependencies: []
priority: high
ordinal: 111000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-11-29: the chat of a code agent should work like the chat of a coding agent. Show only the messages that reach the conversation, not schedule or event invocations of the code. Each conversation turn shows what woke it, as a labelled user-side message: 'from operator' (a chat message), 'from code invocation <id>' (an error or invalid result, linked to the invocation), 'attention request', 'scheduled wake', 'request decision', 'agent.toml update'. Then the full turn as the model ran it: thinking, each tool call with its arguments and result, background tasks and their completion, compaction markers, sub-agent and workflow runs, and the final reply. Long parts collapse and expand, as in coding agent UIs. A running turn updates live (stream or poll). Source: the conversation history in the tree (.hagent/history, harness FileStepStore, TASK-66.18) plus the code_turns rows; no second copy. Pipeline agents keep their current chat.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The chat of a code agent shows only conversation turns, each with a labelled wake source, and no schedule or event invocations of the code
- [ ] #2 Each turn shows thinking, tool calls with arguments and results, background tasks, compaction and the reply, collapsed by default where long, and expandable
- [ ] #3 A running turn updates in the chat while it runs
- [ ] #4 Pipeline agents keep their current chat, and a test proves it
<!-- AC:END -->
