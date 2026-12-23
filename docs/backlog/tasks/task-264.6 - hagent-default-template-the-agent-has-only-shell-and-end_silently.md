---
id: TASK-264.6
title: 'hagent-default-template: the agent has only shell and end_silently'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-23 22:46'
updated_date: '2026-12-23 22:47'
labels: []
dependencies: []
parent_task_id: TASK-264
ordinal: 408000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
hagent-cli can do all that post_message, ask_operator, request_ha_scope and tell_operator did. The operator asked to remove them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each turn of the chat has only the tools shell and end_silently
- [x] #2 A cheap model sends a message, a question and a scope request with the real hagent-cli
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Remove the tools and the code that only they used. Describe the commands in the instructions. Test with the real hagent-cli.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Template commit 8a84205. 249 tests passed. With the real hagent-cli against the stand-in of the playground, gpt-6-luna and gpt-6.1-terra sent a message with quotes, backticks and a dollar sign intact, a question and a scope request, and stayed silent for a routine event. Lost: the retries of tell_operator while the app is away, and the check for a repeated message. The commands do not work in the playground until TASK-264.5. v1.0.0 still has the old tools.
<!-- SECTION:FINAL_SUMMARY:END -->
