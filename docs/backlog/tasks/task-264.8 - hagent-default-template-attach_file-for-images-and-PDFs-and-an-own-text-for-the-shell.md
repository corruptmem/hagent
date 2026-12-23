---
id: TASK-264.8
title: >-
  hagent-default-template: attach_file for images and PDFs, and an own text for
  the shell
status: Done
assignee:
  - '@claude'
created_date: '2026-12-23 23:38'
updated_date: '2026-12-23 23:38'
labels: []
dependencies: []
parent_task_id: TASK-264
ordinal: 411000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The shell gives only text. The operator asked for a tool that only shows a file to the model, in place of read_file, and for an own description of the shell.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 attach_file shows an image or a PDF to the model and refuses another file
- [x] #2 The description of the shell names no tool that the agent does not have
- [x] #3 The page of the playground shows the files
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Write the tool with BinaryContent. Drop the files from the saved history. Replace the description with prepare_tools.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Template commits 8318727 and 7071fe0. 257 tests, the content test and the boot test passed on GitHub. The boot test now waits for the system bus: one run failed without that. An image and a PDF worked with gpt-6-luna and gpt-6.1-terra (OpenAI) and with claude-haiku-5.5 and gpt-6-luna (OpenRouter). The direct Anthropic API is not tried: the playground has no key. Limits: 3.5 MB for each file, 10 MB for each turn. A file stays only until its turn ends, because of TASK-265. v1.0.0 does not have this.
<!-- SECTION:FINAL_SUMMARY:END -->
