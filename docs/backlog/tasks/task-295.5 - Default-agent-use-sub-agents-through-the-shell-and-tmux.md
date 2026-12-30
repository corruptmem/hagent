---
id: TASK-295.5
title: 'Default agent: use sub-agents through the shell and tmux'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 17:42'
labels:
  - default-template
dependencies:
  - TASK-295.3
parent_task_id: TASK-295
priority: high
type: feature
ordinal: 546000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The default agent gives work to a sub-agent: another `agent-cli`, or Codex, Claude Code, Antigravity or pi.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The instructions say when to use a sub-agent, how to brief it, how to get its result, how to stop it, and that it shares the budget and all rights of the agent
- [ ] #2 A one-shot sub-agent wakes the main agent at its end, also after a failure; a sub-agent with an own inbox answers follow-up messages
- [ ] #3 A tested recipe runs Codex, Claude Code and pi at the model API of hagent, with the settings that they need; a program that does not work is named with the reason
- [ ] #4 An end-to-end test with the scripted model runs a main agent and a sub-agent in the playground
- [ ] #5 A machine with 1.2 GB of memory runs the main agent and one sub-agent `agent-cli`; the instructions name the limit
<!-- AC:END -->
