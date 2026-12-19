---
id: TASK-232
title: 'Flaky test: test_the_chat_response_says_that_the_message_waits'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 15:45'
updated_date: '2026-12-18 22:25'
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
- [x] #1 The race is named in the notes
- [ ] #2 The test passes 50 runs in a row under the full suite load
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 lead: the race is in the product. ChatWakes.chat makes the ticket of the message, then saves the wake and calls maybe_start, and only then sets the reason. ChatComponent._code_turn looks at the ticket each few milliseconds, so it could return 'pending' with no reason. Now it looks again until the reason is there, at most 2 s as before. A new test holds the gap open; it fails with the old code. 50 runs of both tests with 4 busy processes pass.

2026-12-10 lead: full check green, pushed (f34c38d0). Criterion 2 is open: the 50 runs had 4 busy processes as load, not the full suite. Run them again during the next full check.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:25
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
