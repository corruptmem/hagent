---
id: TASK-307
title: >-
  Chat: an honest and better looking working message, and a stop button in place
  of send
status: In Progress
assignee: []
created_date: '2027-01-01 00:51'
updated_date: '2027-01-01 00:52'
labels:
  - ui
  - app
dependencies: []
priority: medium
ordinal: 569000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The text Working... stays when an agent crashes or hangs, and when it waits for its budget or a model. It also looks plain, and the stop is a link beside it. The operator wants a better look, the stop in the place of the send button, and more space above the line with the time and the cost.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The chat shows that the agent works only while it holds the message. When its hold ends with no renewal, the chat says that the agent does not respond
- [ ] #2 When the agent waits for its budget or for a model, the chat says so
- [ ] #3 The working message has a clear, calm look in the light and the dark theme, on a phone and a desktop, and respects reduced motion
- [ ] #4 While a turn runs and the message box is empty, an orange stop button takes the place of send. With text in the box, send is back. The stop link is gone
- [ ] #5 The line with the time and the cost has more space above it
- [ ] #6 Screenshots of each state, phone and desktop, light and dark
<!-- AC:END -->
