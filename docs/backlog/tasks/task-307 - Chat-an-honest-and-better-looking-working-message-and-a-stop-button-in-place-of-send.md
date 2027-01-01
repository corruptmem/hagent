---
id: TASK-307
title: >-
  Chat: an honest and better looking working message, and a stop button in place
  of send
status: Done
assignee: []
created_date: '2027-01-01 00:51'
updated_date: '2027-01-01 01:26'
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
- [x] #1 The chat shows that the agent works only while it holds the message. When its hold ends with no renewal, the chat says that the agent does not respond
- [x] #2 When the agent waits for its budget or for a model, the chat says so
- [x] #3 The working message has a clear, calm look in the light and the dark theme, on a phone and a desktop, and respects reduced motion
- [x] #4 While a turn runs and the message box is empty, an orange stop button takes the place of send. With text in the box, send is back. The stop link is gone
- [x] #5 The line with the time and the cost has more space above it
- [x] #6 Screenshots of each state, phone and desktop, light and dark
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The chat says Working, Waiting for budget, Waiting for a model, Waiting in the inbox or Not responding. The app knows it from the hold of the inbox, the budget and the model calls, with no change of the agent. An orange stop button takes the place of send while a turn runs and the box is empty. The links that an agent made stand beside the agent menu, without the words By the agent. Checked on a playground with a real run, and with pictures for phone and desktop, light and dark. Landed as d2167e5d. Not live. No review by another model. Known: after a crash, Not responding comes when the hold ends, after about 2 minutes, or up to 10 for a parked item. Not checked: the stop in Not responding and Waiting for budget, a real screen reader.
<!-- SECTION:FINAL_SUMMARY:END -->
