---
id: TASK-232
title: 'Flaky test: test_the_chat_response_says_that_the_message_waits'
status: To Do
assignee: []
created_date: '2026-12-10 15:45'
labels:
  - test
  - flaky
dependencies: []
ordinal: 323000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Failed once in the full check on 2026-12-10 after the TASK-210.19 merge (sent['turn']['reason'] was None); passed 3 of 3 alone. The response can come before the running turn is visible to the chat state. Find the race and fix the test or the code.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The race is named in the notes
- [ ] #2 The test passes 50 runs in a row under the full suite load
<!-- AC:END -->
