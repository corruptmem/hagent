---
id: TASK-313
title: >-
  Default agent: the model alone manages its context, with one rescue and a
  reset
status: In Progress
assignee: []
created_date: '2027-01-01 01:35'
updated_date: '2027-01-01 01:35'
labels:
  - template
dependencies: []
priority: high
ordinal: 575000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Decision of the operator, 2027-01-01. The program removes old tool results and old messages by itself at 60,000 tokens, with no word to the model, so the agent loses decisions. Remove all automatic context management. The model manages its context with its meter and its edit file. When a call does not fit, the model gets one attempt to clean up. When that fails, the program resets the context and starts a new one that points to the old file. The same rescue applies to other errors that come again and again for one context, for example a safety block.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The program never shortens, drops or clears a part of the context by itself. The automatic compaction, the smaller histories after a refusal and their setting are gone
- [ ] #2 When a call overflows the window, the model gets the context up to the message that caused it, with a note that says what was too large and where its full text is on the disk. It has one attempt to make the context smaller, and then the work goes on
- [ ] #3 When the attempt fails, a new context starts with a fresh system prompt and a note: why, the path of the old context file, and the item that the agent worked on with its ID and its text. The agent goes on with this item
- [ ] #4 The same way covers an error that stays for this context, such as a safety block or a request that the provider refuses. A spent budget, a rate limit, a key fault, a network fault and a fault of the provider do not reset anything
- [ ] #5 A reset cannot loop: when the fresh context fails on the same item too, the item fails with a clear message to the operator, and the next item gets a working context
- [ ] #6 The operator sees a reset in the chat in one short line. No message, no file and no old context is lost
- [ ] #7 The meter tells the model the size, the window and the cost of the history, and warns in time. The instructions say that nobody else does it, also with the skill switched off
- [ ] #8 A crash at each step of the rescue and of the reset leaves a state that goes on
<!-- AC:END -->
