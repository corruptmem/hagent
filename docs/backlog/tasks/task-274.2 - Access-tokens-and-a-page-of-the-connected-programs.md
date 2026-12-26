---
id: TASK-274.2
title: Access tokens and a page of the connected programs
status: Done
assignee: []
created_date: '2026-12-26 03:26'
updated_date: '2026-12-26 04:25'
labels: []
dependencies: []
parent_task_id: TASK-274
priority: high
type: feature
ordinal: 443000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Unattended programs use a token that a person makes. One page shows each program with its access and its last use, and ends it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A person makes a token with a name, agents, permissions and an end date, and sees it one time
- [x] #2 The page lists the OAuth programs and the tokens, and an end takes effect at once
- [x] #3 The chat shows which program sent a message
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Verification: test_a_person_makes_changes_and_ends_a_token and test_the_end_of_a_token in test_outside.py: the list never holds the value, and an end works at once. programs.test.tsx shows the value one time and tests the list, the change and the disconnect. The chat test shows the program and the person. Pictures of the page at 390 and 1440 px in light and dark come from the real app.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A person makes, changes and ends access tokens on Settings > General > Connected programs. The page lists OAuth programs and tokens, and the chat shows the program of each message. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
