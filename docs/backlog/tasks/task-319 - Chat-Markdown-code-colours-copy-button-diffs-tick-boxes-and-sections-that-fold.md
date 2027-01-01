---
id: TASK-319
title: >-
  Chat Markdown: code colours, copy button, diffs, tick boxes and sections that
  fold
status: To Do
assignee: []
created_date: '2027-01-01 01:51'
labels:
  - web
dependencies: []
priority: medium
ordinal: 581000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision of 2027-01-01. Use the forms that GitHub Markdown has, because each model knows them. No new format.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A code block shows colours for the usual languages (YAML, JSON, Python, shell, JavaScript, Jinja), and a button copies it
- [ ] #2 A block with the language diff shows added and removed lines in colour and with a sign
- [ ] #3 - [ ] and - [x] show as tick boxes that a person cannot change
- [ ] #4 details and summary show as a section that folds. No other HTML works, and a test proves it
- [ ] #5 A text that still grows shows without jumps, and the colours load only when a chat has code
<!-- AC:END -->
