---
id: TASK-264.7
title: 'hagent-default-template: the shell tool of the Pydantic AI harness, and tmux'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-23 23:22'
updated_date: '2026-12-23 23:22'
labels: []
dependencies: []
parent_task_id: TASK-264
ordinal: 409000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator asked to replace the own shell tool with the tool shell of the harness, with no blocked commands, the whole environment and no hidden secrets, and to add tmux to the machine image and the playground.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The own shell tool is gone and the agent uses the tool shell of the harness
- [x] #2 No command is blocked, each command gets the environment of the agent, and no output is hidden
- [x] #3 tmux works in the machine image and in the playground
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Use Shell with tools=[shell]. Give the skills and the shell one workspace. Add tmux. Test with cheap models and in a machine.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Template commit 57d9b0e. 254 tests, the image content test and the boot test passed on GitHub. gpt-6-luna and gpt-6.1-terra used a slow command, tmux, a background server and bash correctly in the playground. The step in the chat is the comment in the first line of the command, because the tool has no summary. The wait is at most 270 s; a longer command continues. The agent deletes the logs of ended commands after one day. Processes from the shell stop when agentd restarts. v1.0.0 does not have this.
<!-- SECTION:FINAL_SUMMARY:END -->
