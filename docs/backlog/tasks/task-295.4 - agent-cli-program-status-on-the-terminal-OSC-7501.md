---
id: TASK-295.4
title: 'agent-cli: program status on the terminal (OSC 7501)'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 17:42'
updated_date: '2026-12-30 23:23'
labels:
  - default-template
dependencies:
  - TASK-295.2
parent_task_id: TASK-295
priority: medium
type: feature
ordinal: 545000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A terminal that knows OSC 7501 shows if the agent works, waits, is blocked or is done.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 agent-cli asks the attached terminal first and reports only after a good answer; it never waits long, and typed text does not get lost
- [x] #2 It uses the terminal and not stdout, only in the foreground, and never when stdout is a pipe that would get the bytes
- [x] #3 `--no-tty` never opens the terminal, and a sub-agent from the shell tool never uses the terminal of its parent
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
agent-cli shows its status (idle, working, blocked, done, error) in a terminal that knows OSC 7501. A one-shot run shows none, so that no typed text gets lost. A real terminal showed it. On main in c808d3df.
<!-- SECTION:FINAL_SUMMARY:END -->
