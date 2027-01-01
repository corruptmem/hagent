---
id: TASK-319
title: >-
  Chat Markdown: code colours, copy button, diffs, tick boxes and sections that
  fold
status: Done
assignee: []
created_date: '2027-01-01 01:51'
updated_date: '2027-01-01 03:12'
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
- [x] #1 A code block shows colours for the usual languages (YAML, JSON, Python, shell, JavaScript, Jinja), and a button copies it
- [x] #2 A block with the language diff shows added and removed lines in colour and with a sign
- [x] #3 - [ ] and - [x] show as tick boxes that a person cannot change
- [x] #4 details and summary show as a section that folds. No other HTML works, and a test proves it
- [x] #5 A text that still grows shows without jumps, and the colours load only when a chat has code
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code blocks have colours for the usual languages and a small copy button, diff blocks show added and removed lines, - [ ] and - [x] show as tick boxes, and details with summary shows as a fold. No other HTML works. The highlighter (lowlight, 15 kB gzip) loads in a worker only when a chat has code. On a phone the header shows the health as a dot, so the name of the agent fits. An independent review found 2 faults and 5 small points; the faults are fixed. Landed as 2d63212f. Not live. Not checked: a real phone.
<!-- SECTION:FINAL_SUMMARY:END -->
