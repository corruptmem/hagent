---
id: TASK-297.3
title: 'Default agent: four built-in skills'
status: Done
assignee: []
created_date: '2026-12-31 03:12'
updated_date: '2026-12-31 06:10'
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
- [x] #1 Each command and example in a skill ran in a playground machine or an image
- [x] #2 instructions.md is shorter, names the skills, and keeps each safety rule
- [x] #3 With a real model, the agent loads the right skill for a fitting task and does the task (transcripts in the report)
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Four built-in skills: systemd-services, own-code, shell-and-sub-agents and own-context. The examples ran in a playground or in the built image. gpt-6-luna and gpt-6.1-terra each loaded the right skill, made a page as a service and put a link to it in the header. Landed as 3df3f189 after a review by another company's model.
<!-- SECTION:FINAL_SUMMARY:END -->
