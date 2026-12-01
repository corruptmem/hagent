---
id: TASK-88
title: Start a new conversation for a code agent
status: To Do
assignee: []
created_date: '2026-12-01 01:20'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 131000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent continues its conversation from the newest complete snapshot in .hagent/history (StepPersistence). There is no operator action to start over. Seen live 2026-12-01: OpenAI blocked every request of one agent ('This request was blocked by our safety systems. Reason: Potentially unintended activity.') at the first request of each turn, so the stored conversation itself is refused and the agent cannot run at all. Add an operator action (API route and a button in the agent view): start a new conversation. The app archives the current conversation (it stays in git and in conversation search), and the next turn starts with no carried history: the instructions, OPERATOR.md, AGENTS.md, the persisted plan and the wake reasons, plus a short note that a new conversation started and that knowledge/ holds the agent's notes. Also offer it automatically as a hint when a turn fails with a provider content refusal twice in a row.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator can start a new conversation for a code agent through the API and the UI; the next turn sends no earlier messages
- [ ] #2 The old conversation stays in git and remains searchable with search_conversation_history
- [ ] #3 The persisted plan, knowledge/ and state/ are unchanged
- [ ] #4 Two provider content refusals in a row show the operator a hint with the action
- [ ] #5 docs/api.md and the design describe the route
<!-- AC:END -->
