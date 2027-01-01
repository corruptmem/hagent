---
id: TASK-311
title: 'Default agent: no second message when the turn already posted one'
status: In Progress
assignee: []
created_date: '2027-01-01 01:20'
updated_date: '2027-01-01 01:20'
labels:
  - template
dependencies: []
priority: high
type: bug
ordinal: 573000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An event in the default inbox woke the agent. It answered with hagent-cli message post and then ended with a plain text. The program said: this text did not reach the operator, send it now. So the agent posted the same message again. The program must know what the turn posted.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 When the turn already posted a message to the operator, a plain text at the end gives no request to send it again, and no second message
- [ ] #2 When the turn posted nothing, the program still asks one time, so a real result is not lost
- [ ] #3 The same holds for a post in a room
<!-- AC:END -->
