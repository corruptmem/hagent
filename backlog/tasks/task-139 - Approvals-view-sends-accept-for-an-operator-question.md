---
id: TASK-139
title: Approvals view sends accept for an operator question
status: Done
assignee: []
created_date: '2026-12-03 01:12'
updated_date: '2026-12-03 01:12'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 182000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-03: answering a Climate Fusion operator.ask question on the Inspect > Approvals detail view failed with invalid_body "a question takes 'answer' or 'reject'": the view offered Accept and Reject for every request. Fix: the detail view shows the question card (options and text) of the Waiting for you list for a question.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A question on the Approvals detail view is answered with its options; test
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Lead fix: the Approvals detail view uses the QuestionCard of the Waiting for you list for questions; frontend test added; released in 0.5.36.
<!-- SECTION:FINAL_SUMMARY:END -->
