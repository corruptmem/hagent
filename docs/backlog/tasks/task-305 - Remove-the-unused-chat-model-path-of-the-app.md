---
id: TASK-305
title: Remove the unused chat-model path of the app
status: In Progress
assignee: []
created_date: '2026-12-31 22:14'
updated_date: '2026-12-31 22:14'
labels:
  - app
dependencies: []
priority: medium
ordinal: 565000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The router keeps a factory for chat models but never calls it. The agents call the models through the relay since the change to machine agents only. Much of providers/chat.py, anthropic_model.py, breakpoints.py and retry.py is dead, but the relay, the prices, the catalogue and the skills still use some helpers. Cut the dead part and make the Pydantic AI dependency and the start of the app smaller.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The factory, the router part that keeps it, and all code that only they reach are gone, with their tests
- [ ] #2 The relay, the spend, the prices, the model list, the effort limits and the decision models behave as before. The tests of these parts pass with no change of what they expect
- [ ] #3 No dead helper stays in providers: a search of each public name shows a user
- [ ] #4 The dependency on Pydantic AI has only the parts that the app uses, or is gone. The image size before and after is stated
- [ ] #5 The import time and the memory of the app at the start are measured before and after
- [ ] #6 The documents name no removed part
<!-- AC:END -->
