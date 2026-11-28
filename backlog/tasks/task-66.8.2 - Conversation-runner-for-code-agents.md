---
id: TASK-66.8.2
title: Conversation runner for code agents
status: Done
assignee: []
created_date: '2026-11-28 19:37'
updated_date: '2026-11-28 21:52'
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
- [x] #1 With code_agents off, no behaviour changes, and a test proves it
- [x] #2 The turn instructions hold OPERATOR.md before AGENTS.md, and the preamble states that OPERATOR.md wins on a conflict
- [x] #3 The preamble tells the agent to commit durable files in state/ and to git-ignore high-churn files
- [x] #4 The change lines of each agent_toml_applied event (TASK-66.6) reach the history of the code agent as update entries, and a test proves it
- [x] #5 Tests use Pydantic AI test or function models and need no provider API
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Conversation runner for code agents on a Pydantic AI Agent with harness capabilities, behind the code_agents flag, bound to the waker of TASK-66.8.1. Instructions: preamble, OPERATOR.md in a registered hagent_operator element (escaped everywhere else; only that element is operator text), skills, AGENTS.md (capped at 32 KiB; nested AGENTS.md off), then state and wake reasons, with agent-controlled text in data frames and an Agent files part for cut or skipped files. History in the harness SqliteStepStore (3 snapshots per turn), ConversationSearch for the own agent, compaction tied to the new turns.max_tokens (default 2,000,000), caching, DetectLoops, commit reminders and tool-argument repair; a wall-time limit turns.max_minutes (default 30). Every executor tool keeps scope, budgets, audit and shadow mode. agent.toml change lines reach the history as update entries. Reloads at turn end only when the code changed, failures occurred, or a block on old code needs one retry, so blocks do not flap. Verified: mise run check (3347 app tests), 139 conversation tests on function models, and an independent review (4 should-fix, all fixed).
<!-- SECTION:FINAL_SUMMARY:END -->
