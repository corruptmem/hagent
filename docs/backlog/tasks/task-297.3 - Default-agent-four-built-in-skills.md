---
id: TASK-297.3
title: 'Default agent: four built-in skills'
status: In Progress
assignee: []
created_date: '2026-12-31 03:12'
labels: []
dependencies: []
parent_task_id: TASK-297
priority: high
type: feature
ordinal: 551000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Skills: (a) services as systemd units, (b) where to start when the agent changes itself or writes services that subscribe to events, (c) the shell tool, tmux, rg and files for sub-agents, edits, background work, waits, shared memory and talk between sub-agents, (d) how and when to edit its own context. The long how-to parts of instructions.md move into the skills, so that each turn costs less.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each command and example in a skill ran in a playground machine or an image
- [ ] #2 instructions.md is shorter, names the skills, and keeps each safety rule
- [ ] #3 With a real model, the agent loads the right skill for a fitting task and does the task (transcripts in the report)
<!-- AC:END -->
