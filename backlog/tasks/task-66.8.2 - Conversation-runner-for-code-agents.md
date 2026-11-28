---
id: TASK-66.8.2
title: Conversation runner for code agents
status: To Do
assignee: []
created_date: '2026-11-28 19:37'
labels:
  - code-first
dependencies:
  - TASK-66.8.1
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: high
type: feature
ordinal: 96000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run a conversation turn of a code agent with a Pydantic AI Agent and the harness capabilities (design-code-first 11.2, 11.3, 19): the instructions in the order preamble, OPERATOR.md, AGENTS.md (RepoContext), skills (Skills), state and wake reasons; StepPersistence on a SQLite store in the app database (the harness has no SQLite store); ConversationSearch; compaction; caching; DetectLoops; SystemReminders; RepairToolArguments. The runner binds to the turn-starter protocol of TASK-66.8.1. Read the TASK-66.8 implementation notes (N2 crash note, agent.toml history entries).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With code_agents off, no behaviour changes, and a test proves it
- [ ] #2 The turn instructions hold OPERATOR.md before AGENTS.md, and the preamble states that OPERATOR.md wins on a conflict
- [ ] #3 The preamble tells the agent to commit durable files in state/ and to git-ignore high-churn files
- [ ] #4 The change lines of each agent_toml_applied event (TASK-66.6) reach the history of the code agent as update entries, and a test proves it
- [ ] #5 Tests use Pydantic AI test or function models and need no provider API
<!-- AC:END -->
