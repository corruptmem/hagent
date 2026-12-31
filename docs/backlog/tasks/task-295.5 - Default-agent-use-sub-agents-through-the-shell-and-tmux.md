---
id: TASK-295.5
title: 'Default agent: use sub-agents through the shell and tmux'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 17:42'
updated_date: '2026-12-31 00:27'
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
- [x] #1 The instructions say when to use a sub-agent, how to brief it, how to get its result, how to stop it, and that it shares the budget and all rights of the agent
- [x] #2 A one-shot sub-agent wakes the main agent at its end, also after a failure; a sub-agent with an own inbox answers follow-up messages
- [x] #3 A tested recipe runs Codex, Claude Code and pi at the model API of hagent, with the settings that they need; a program that does not work is named with the reason
- [x] #4 An end-to-end test with the scripted model runs a main agent and a sub-agent in the playground
- [x] #5 A machine with 1.2 GB of memory runs the main agent and one sub-agent `agent-cli`; the instructions name the limit
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The default agent works with sub-agents through the shell and tmux. Its instructions say when and how, and programs.md has the settings of Codex, Claude Code and pi, each tried with a scripted model. Antigravity does not work: it speaks only the Gemini API. The main agent and one sub-agent use about 400 MB. Also fixed: a stall of the computer no longer ends a turn. Not checked: a real model, a real machine with systemd, and the build of the image. Only new machines get this. On main in 81e2bfab.
<!-- SECTION:FINAL_SUMMARY:END -->
